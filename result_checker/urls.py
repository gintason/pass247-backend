from django.urls import path

from . import views

app_name = 'result_checker'

urlpatterns = [
    path('plans/', views.plans, name='plans'),
    path('verify-jamb/', views.verify_jamb, name='verify-jamb'),
    path('orders/', views.orders, name='orders'),
    path('orders/<str:reference>/', views.order_detail, name='order-detail'),
]
