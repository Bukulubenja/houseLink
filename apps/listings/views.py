"""Public listing pages. Only bookable listings are shown; contact details and directions
never appear here (the assigned broker gets them once a viewing is paid)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from . import saved, selectors
from .forms import SearchForm
from .models import APPROX_RADIUS_METRES, Property

MAP_CENTRE = {"lat": 0.354, "lng": 32.617, "zoom": 14}  # Ntinda

PAGE_SIZE = 12


@require_GET
def property_list(request: HttpRequest) -> HttpResponse:
    form = SearchForm(request.GET or None)
    filters = selectors.SearchFilters()
    if form.is_bound and form.is_valid():
        data = form.cleaned_data
        filters = selectors.SearchFilters(
            area=data["area"],
            min_rent=data["min_rent"],
            max_rent=data["max_rent"],
            bedrooms=data["bedrooms"],
            kind=data["kind"],
        )
    page = Paginator(selectors.search(filters), PAGE_SIZE).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "listings/list.html",
        {
            "form": form,
            "page": page,
            "query": query.urlencode(),
            "saved_ids": saved.saved_ids(request.user),
        },
    )


@require_GET
def property_map(request: HttpRequest) -> HttpResponse:
    """Every shown home as an approximate circle: never the exact house (see approximate())."""
    homes = selectors.search(selectors.SearchFilters()).filter(approx_latitude__isnull=False)
    points = [
        {
            "title": home.title,
            "area": home.area,
            "rent": f"UGX {home.rent_ugx:,} / month",
            "url": reverse("listings:detail", args=[home.pk]),
            "photo": home.photos.all()[0].url if home.photos.all() else "",
            "lat": float(home.approx_latitude),
            "lng": float(home.approx_longitude),
            "sample": home.is_sample,
        }
        for home in homes
    ]
    return render(
        request,
        "listings/map.html",
        {"points": points, "radius": APPROX_RADIUS_METRES, "centre": MAP_CENTRE},
    )


@require_GET
def property_detail(request: HttpRequest, pk: str) -> HttpResponse:
    prop = get_object_or_404(Property.objects.prefetch_related("photos"), pk=pk)
    if not prop.is_shown:
        raise Http404
    return render(
        request,
        "listings/detail.html",
        {
            "property": prop,
            "verification": prop.latest_approved_verification,
            "is_saved": prop.pk in saved.saved_ids(request.user),
            "radius": APPROX_RADIUS_METRES,
        },
    )


@login_required
@require_POST
def toggle_saved(request: HttpRequest, pk: str) -> HttpResponse:
    prop = get_object_or_404(Property, pk=pk)
    try:
        now_saved = saved.toggle(user=request.user, prop=prop)
    except Property.DoesNotExist as exc:
        raise Http404 from exc
    except saved.SaveLimitReached:
        messages.error(request, f"You can save up to {saved.MAX_SAVED} homes. Remove some first.")
    else:
        messages.success(request, "Saved." if now_saved else "Removed from saved homes.")
    back = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(back)
    return redirect("listings:detail", pk=prop.pk)


@login_required
@require_GET
def saved_list(request: HttpRequest) -> HttpResponse:
    return render(request, "listings/saved.html", {"saved": saved.saved_for(request.user)})
