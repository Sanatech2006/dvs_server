"""URL routes for valuation resources (templates, packets, uploads, assignments, evaluation)."""
from django.urls import path

from .views import (
    AnswerScriptBulkDeleteView,
    AnswerScriptDeleteView,
    AnswerScriptListView,
    AnswerScriptPdfServeView,
    AnswerScriptPreviewView,
    AnswerScriptUploadView,
    AssignScriptsView,
    AssignmentHistoryListView,
    EligibleScriptsForExaminerView,
    ExaminerAssignedScriptsView,
    ExaminerScriptEvaluationDetailView,
    PacketBulkImportView,
    PacketBulkPreviewView,
    PacketDetailView,
    PacketListCreateView,
    PacketTemplateDownloadView,
    QuestionTemplateDetailView,
    QuestionTemplateListCreateView,
    UnassignScriptView,
)

app_name = 'valuation'

urlpatterns = [
    path('templates/', QuestionTemplateListCreateView.as_view(), name='template_list_create'),
    path('templates/<int:pk>/', QuestionTemplateDetailView.as_view(), name='template_detail'),
    path('packets/', PacketListCreateView.as_view(), name='packet_list_create'),
    path('packets/template/', PacketTemplateDownloadView.as_view(), name='packet_template'),
    path('packets/bulk-preview/', PacketBulkPreviewView.as_view(), name='packet_bulk_preview'),
    path('packets/bulk-import/', PacketBulkImportView.as_view(), name='packet_bulk_import'),
    path('packets/<int:pk>/', PacketDetailView.as_view(), name='packet_detail'),
    path('scripts/', AnswerScriptListView.as_view(), name='script_list'),
    path('scripts/preview/', AnswerScriptPreviewView.as_view(), name='script_preview'),
    path('scripts/upload/', AnswerScriptUploadView.as_view(), name='script_upload'),
    path('scripts/bulk-delete/', AnswerScriptBulkDeleteView.as_view(), name='script_bulk_delete'),
    path('scripts/<int:pk>/', AnswerScriptDeleteView.as_view(), name='script_delete'),
    path('scripts/<int:pk>/pdf/', AnswerScriptPdfServeView.as_view(), name='script_pdf'),
    path('assignments/eligible/', EligibleScriptsForExaminerView.as_view(), name='assignments_eligible'),
    path('assignments/assign/', AssignScriptsView.as_view(), name='assignments_assign'),
    path('assignments/history/', AssignmentHistoryListView.as_view(), name='assignments_history'),
    path('assignments/<int:pk>/unassign/', UnassignScriptView.as_view(), name='assignments_unassign'),
    path('examiner/scripts/', ExaminerAssignedScriptsView.as_view(), name='examiner_scripts'),
    path('examiner/scripts/<int:pk>/', ExaminerScriptEvaluationDetailView.as_view(), name='examiner_script_detail'),
]
