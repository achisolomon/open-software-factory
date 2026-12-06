resource "google_billing_budget" "monthly_spend" {
  billing_account = var.billing_account
  display_name    = "[P3] Monthly spend of example-project and its 22 teams (prod)"

  amount {
    specified_amount {
      currency_code = "USD"
      units         = "500"
    }
  }

  threshold_rules {
    threshold_percent = 0.8
  }

  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "CURRENT_SPEND"
  }
}
