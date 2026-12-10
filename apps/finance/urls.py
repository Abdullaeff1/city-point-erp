from django.urls import path

from apps.finance import views

app_name = "finance"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path(
        "lease-applications/",
        views.LeaseApplicationsView.as_view(),
        name="lease_applications",
    ),
    path(
        "lease-applications/<int:pk>/",
        views.LeaseApplicationDetailView.as_view(),
        name="lease_application_detail",
    ),
    path("charges/", views.ChargesView.as_view(), name="charges"),
    path("invoices/", views.InvoicesView.as_view(), name="invoices"),
    path("invoices/export.xlsx", views.InvoiceExportView.as_view(), name="invoices_export"),
    path("invoices/<str:code>/", views.InvoiceDetailView.as_view(), name="invoice_detail"),
    path("payments/", views.PaymentsView.as_view(), name="payments"),
    path(
        "payment-evidence/",
        views.PaymentEvidenceQueueView.as_view(),
        name="payment_evidence",
    ),
    path(
        "documents/<int:pk>/download/",
        views.FinanceDocumentDownloadView.as_view(),
        name="document_download",
    ),
    path(
        "approved-purchases/",
        views.ApprovedPurchasesView.as_view(),
        name="approved_purchases",
    ),
    path(
        "approved-purchases/<str:code>/",
        views.ApprovedPurchaseDetailView.as_view(),
        name="approved_purchase_detail",
    ),
    path("notifications/", views.FinanceNotificationsView.as_view(), name="notifications"),
    path("payables/", views.PayablesView.as_view(), name="payables"),
    path("payables/new/", views.PayableCreateView.as_view(), name="payable_create"),
    path("payables/<str:code>/", views.PayableDetailView.as_view(), name="payable_detail"),
    path("creditors/", views.CreditorsView.as_view(), name="creditors"),
    path(
        "creditors/<int:party_id>/",
        views.CreditorDetailView.as_view(),
        name="creditor_detail",
    ),
    path(
        "creditors/qaima/<str:code>/confirm/",
        views.CreditorOfficialConfirmView.as_view(),
        name="creditor_official_confirm",
    ),
    path("debtors/", views.DebtorsView.as_view(), name="debtors"),
    path("subaccounts/", views.SubaccountsView.as_view(), name="subaccounts"),
    path("aging/", views.AgingView.as_view(), name="aging"),
    path("aging/export.xlsx", views.AgingExportView.as_view(), name="aging_export"),
    path("residents/", views.ResidentsView.as_view(), name="residents"),
    path(
        "residents/<slug:slug>/",
        views.ResidentDetailView.as_view(),
        name="resident_detail",
    ),
    path("accounts/", views.AccountsView.as_view(), name="accounts"),
    path("journals/", views.JournalsView.as_view(), name="journals"),
    path("journals/new/", views.JournalCreateView.as_view(), name="journal_create"),
    path("journals/<str:code>/", views.JournalDetailView.as_view(), name="journal_detail"),
    path("trial-balance/", views.TrialBalanceView.as_view(), name="trial_balance"),
    path(
        "trial-balance/export.xlsx",
        views.TrialBalanceExportView.as_view(),
        name="trial_balance_export",
    ),
    path("periods/", views.PeriodsView.as_view(), name="periods"),
    path(
        "building-equipment/",
        views.BuildingEquipmentListView.as_view(),
        name="building_equipment",
    ),
    path(
        "building-inventory/",
        views.BuildingInventoryListView.as_view(),
        name="building_inventory",
    ),
]
