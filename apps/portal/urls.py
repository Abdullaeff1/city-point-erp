from django.urls import path

from apps.portal import views, ventilation_views

app_name = "portal"

urlpatterns = [
    path("choose/", views.ChooseCompaniesView.as_view(), name="choose_companies"),
    path("", views.HomeView.as_view(), name="home"),
    path("company/", views.CompanyProfileView.as_view(), name="company_profile"),
    path("spaces/", views.SpacesView.as_view(), name="spaces"),
    path("spaces/<str:code>/", views.SpaceDetailView.as_view(), name="space_detail"),
    path("ventilation/", ventilation_views.PortalVentilationIndexView.as_view(), name="ventilation"),
    path(
        "ventilation/c/<int:company_id>/floors/<int:floor_id>/",
        ventilation_views.PortalVentilationFloorView.as_view(),
        name="ventilation_floor",
    ),
    path(
        "ventilation/c/<int:company_id>/devices/<int:pk>/launch/",
        ventilation_views.PortalVentilationDeviceLaunchView.as_view(),
        name="ventilation_device_launch",
    ),
    path(
        "drawings/<int:pk>/request/",
        views.PortalDrawingAccessRequestView.as_view(),
        name="drawing_access_request",
    ),
    path(
        "drawings/<int:pk>/download/",
        views.PortalDrawingDownloadView.as_view(),
        name="drawing_download",
    ),
    path("requests/new/", views.RequestCreateView.as_view(), name="request_new"),
    path("requests/active/", views.RequestListView.as_view(), {"scope": "active"}, name="requests_active"),
    path("requests/history/", views.RequestListView.as_view(), {"scope": "history"}, name="requests_history"),
    path("requests/<str:code>/", views.RequestDetailView.as_view(), name="request_detail"),
    path("alerts/", views.AlertsView.as_view(), name="alerts"),
    path("employees/access/", views.EmployeeAccessView.as_view(), name="employees"),
    path("employees/access/export/", views.EmployeesAccessExportView.as_view(), name="employees_access_export"),
    path("employees/new/", views.EmployeeCreateView.as_view(), name="employee_create"),
    path(
        "employees/access/<int:pk>/",
        views.EmployeeAccessDetailView.as_view(),
        name="employee_access_detail",
    ),
    path(
        "employees/access/<int:pk>/export/",
        views.EmployeesAccessExportView.as_view(),
        name="employee_access_export",
    ),
    path("guests/", views.GuestsView.as_view(), name="guests"),
    path("guests/<int:pk>/checkout/", views.GuestCheckoutView.as_view(), name="guest_checkout"),
    path("announcements/", views.AnnouncementsView.as_view(), name="announcements"),
    path(
        "announcements/attachments/<int:pk>/",
        views.AnnouncementAttachmentDownloadView.as_view(),
        name="announcement_attachment",
    ),
    path("documents/", views.DocumentsView.as_view(), name="documents"),
    path("documents/<int:pk>/download/", views.DocumentDownloadView.as_view(), name="document_download"),
    path("invoices/", views.InvoicesView.as_view(), name="invoices"),
    path("invoices/<str:code>/", views.InvoiceDetailView.as_view(), name="invoice_detail"),
    path(
        "invoices/<str:code>/official/",
        views.InvoiceOfficialDownloadView.as_view(),
        name="invoice_official_download",
    ),
    path("procedures/", views.BuildingProceduresView.as_view(), name="building_procedures"),
    path(
        "procedures/<int:pk>/download/",
        views.BuildingProcedureDownloadView.as_view(),
        name="building_procedure_download",
    ),
    path("guide/", views.UserGuideView.as_view(), name="user_guide"),
]
