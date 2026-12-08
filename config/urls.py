from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "House Link administration"

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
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
