"""
URL configuration riêng cho cổng tài xế (mặc định chạy ở http://127.0.0.1:8001/).

Chỉ phục vụ cổng lái xe và các endpoint API đi kèm, không phơi bày trang
quản trị admin trên cổng này. Bật bằng biến môi trường:

    DJANGO_ROOT_URLCONF=vehicle_management.urls_driver \
        python manage.py runserver 127.0.0.1:8001
"""
from django.conf import settings
from django.conf.urls.static import static
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView


def health(request):
    return HttpResponse('ok', content_type='text/plain')


urlpatterns = [
    path('health/', health, name='health'),
    path('driver/', include('apps.operations.driver_urls')),
    # Mở trang gốc của cổng 8001 sẽ đưa thẳng vào ứng dụng lái xe.
    path('', RedirectView.as_view(url='/driver/', permanent=False)),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
