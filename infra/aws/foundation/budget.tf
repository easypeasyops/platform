# A monthly budget on the account's cost, with email alerts at half, 90% and all of it, and
# when the month's forecast passes it. A budget alerts, it doesn't stop spending: the EKS
# run's teardown and reaper do. The account holds nothing but the platform, so its spend is
# the runs' cost: a Free-plan account has no cost allocation tags to split it by run-id.
resource "aws_budgets_budget" "monthly" {
  name         = "platform monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  # Cost before credits: while the sign-up credits last, cost after them stays near $0 and
  # no alert would fire, even for a cluster a run failed to tear down.
  cost_types {
    include_credit = false
    include_refund = false
  }

  dynamic "notification" {
    for_each = [50, 90, 100]
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = [var.budget_email]
    }
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}
