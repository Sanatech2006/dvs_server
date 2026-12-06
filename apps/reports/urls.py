"""URL routes for reporting resources."""
from django.urls import path

from .views import ReportsExportExcelView, ReportsExportPdfView, ReportsOverviewView

app_name = 'reports'

urlpatterns = [
    path('overview/', ReportsOverviewView.as_view(), name='reports_overview'),
    path('export/', ReportsExportExcelView.as_view(), name='reports_export'),
    path('export-pdf/', ReportsExportPdfView.as_view(), name='reports_export_pdf'),
]
