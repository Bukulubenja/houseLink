"""Search-engine plumbing: sitemap, robots.txt, and which pages search engines may index."""

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

from apps.listings.models import Property

# Signed-in, staff and transactional areas: never useful in search results. Kept out by
# robots.txt and, for anything that gets crawled anyway, an X-Robots-Tag header.
PRIVATE_PREFIXES = (
    "/accounts/",
    "/viewings/",
    "/broker/",
    "/payments/",
    "/ops/",
    "/messages/",
    "/landlord/",
    "/review/",
    "/homes/saved/",
)


def site_url() -> str:
    host = settings.CANONICAL_HOST
    return f"https://{host}" if host else ""


class StaticPagesSitemap(Sitemap):
    protocol = "https"
    changefreq = "weekly"

    def items(self) -> list[str]:
        return [
            "core:home",
            "listings:list",
            "listings:map",
            "core:terms",
            "core:privacy",
            "core:refunds",
        ]

    def location(self, item: str) -> str:
        return reverse(item)

    def priority(self, item: str) -> float:
        return {"core:home": 1.0, "listings:list": 0.9, "listings:map": 0.6}.get(item, 0.3)


class HomesSitemap(Sitemap):
    """Real, bookable homes only: sample listings are stock photos and stay out of search."""

    protocol = "https"
    changefreq = "daily"
    priority = 0.8

    def items(self):
        return Property.objects.bookable().order_by("-updated_at")

    def location(self, item: Property) -> str:
        return reverse("listings:detail", args=[item.pk])

    def lastmod(self, item: Property):
        return item.updated_at


SITEMAPS = {"pages": StaticPagesSitemap, "homes": HomesSitemap}


@require_GET
@cache_control(max_age=86400, public=True)
def robots_txt(request: HttpRequest) -> HttpResponse:
    # The admin path is deliberately not listed: naming it here would publish it.
    base = site_url() or request.build_absolute_uri("/").rstrip("/")
    lines = [
        "User-agent: *",
        *(f"Disallow: {prefix}" for prefix in PRIVATE_PREFIXES),
        "Allow: /",
        "",
        f"Sitemap: {base}{reverse('sitemap')}",
    ]
    body = "\n".join(lines) + "\n"
    return HttpResponse(body, content_type="text/plain; charset=utf-8")
