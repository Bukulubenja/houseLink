from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path
from django.views.decorators.cache import cache_page

from apps.core.seo import SITEMAPS, robots_txt

admin.site.site_header = "House Link administration"

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path("robots.txt", robots_txt, name="robots_txt"),
    path(
        "sitemap.xml",
        cache_page(60 * 60)(sitemap),
        {"sitemaps": SITEMAPS},
        name="sitemap",
    ),
    path("accounts/", include("apps.accounts.urls")),
    path("homes/", include("apps.listings.urls")),
    path("viewings/", include("apps.bookings.urls")),
    path("broker/", include("apps.bookings.broker_urls")),
    path("payments/", include("apps.payments.urls")),
    path("ops/", include("apps.ops.urls")),
    path("messages/", include("apps.chat.urls")),
    path("landlord/", include("apps.landlords.urls")),
    path("review/", include("apps.landlords.review_urls")),
    path("", include("apps.core.urls")),
]

if settings.DEBUG:  # local development only; production serves uploads from object storage
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
