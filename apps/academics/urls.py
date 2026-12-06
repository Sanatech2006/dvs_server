"""URL routes for academic resources (courses, examinations, students)."""
from django.urls import path

from .views import (
    CourseBulkDeleteView,
    CourseBulkImportView,
    CourseBulkPreviewView,
    CourseDetailView,
    CourseListCreateView,
    CourseTemplateDownloadView,
    ExaminationDetailView,
    ExaminationListCreateView,
    StudentBulkDeleteView,
    StudentBulkImportView,
    StudentBulkPreviewView,
    StudentDetailView,
    StudentListCreateView,
    StudentTemplateDownloadView,
)

app_name = 'academics'

urlpatterns = [
    path('courses/', CourseListCreateView.as_view(), name='course_list_create'),
    path('courses/template/', CourseTemplateDownloadView.as_view(), name='course_template'),
    path('courses/bulk-preview/', CourseBulkPreviewView.as_view(), name='course_bulk_preview'),
    path('courses/bulk-import/', CourseBulkImportView.as_view(), name='course_bulk_import'),
    path('courses/bulk-delete/', CourseBulkDeleteView.as_view(), name='course_bulk_delete'),
    path('courses/<int:pk>/', CourseDetailView.as_view(), name='course_detail'),
    path('examinations/', ExaminationListCreateView.as_view(), name='examination_list_create'),
    path('examinations/<int:pk>/', ExaminationDetailView.as_view(), name='examination_detail'),
    path('students/', StudentListCreateView.as_view(), name='student_list_create'),
    path('students/template/', StudentTemplateDownloadView.as_view(), name='student_template'),
    path('students/bulk-preview/', StudentBulkPreviewView.as_view(), name='student_bulk_preview'),
    path('students/bulk-import/', StudentBulkImportView.as_view(), name='student_bulk_import'),
    path('students/bulk-delete/', StudentBulkDeleteView.as_view(), name='student_bulk_delete'),
    path('students/<int:pk>/', StudentDetailView.as_view(), name='student_detail'),
]
