"""JWT authentication and StaffMaster management URL routes."""
from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView, TokenVerifyView

from .views import (
    CurrentUserView,
    CustomTokenObtainPairView,
    StaffBulkDeleteView,
    StaffBulkImportView,
    StaffBulkPreviewView,
    StaffDepartmentListView,
    StaffDetailView,
    StaffListCreateView,
    StaffTemplateDownloadView,
)

app_name = 'accounts'

urlpatterns = [
    path('token/', CustomTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('token/verify/', TokenVerifyView.as_view(), name='token_verify'),
    path('me/', CurrentUserView.as_view(), name='current_user'),
    path('staff/', StaffListCreateView.as_view(), name='staff_list_create'),
    path('staff/departments/', StaffDepartmentListView.as_view(), name='staff_departments'),
    path('staff/template/', StaffTemplateDownloadView.as_view(), name='staff_template'),
    path('staff/bulk-preview/', StaffBulkPreviewView.as_view(), name='staff_bulk_preview'),
    path('staff/bulk-import/', StaffBulkImportView.as_view(), name='staff_bulk_import'),
    path('staff/bulk-delete/', StaffBulkDeleteView.as_view(), name='staff_bulk_delete'),
    path('staff/<int:pk>/', StaffDetailView.as_view(), name='staff_detail'),
]
