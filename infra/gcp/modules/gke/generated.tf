# The values of the secrets a run makes itself (decided 2026-11-21: written at create), as
# kind's generators make them (deploy/secrets/generated.yaml): a random value per property,
# the secret's JSON. Never kept in the run's state (PT-141): each value is ephemeral and
# reaches Secret Manager through the version's write-only attribute, so the state holds
# neither the values nor the JSON. A run makes each version once (secret_data_wo_version).
locals {
  generated = { for p in flatten([
    for id, props in var.generated_secrets : [for prop in props : { id = id, prop = prop }]
  ]) : "${p.id}/${p.prop}" => p }
}

ephemeral "random_password" "generated" {
  for_each = local.generated

  length  = 24
  special = false
}

resource "google_secret_manager_secret_version" "generated" {
  for_each = var.generated_secrets

  secret = google_secret_manager_secret.this[each.key].id
  secret_data_wo = jsonencode({
    for prop in each.value : prop => ephemeral.random_password.generated["${each.key}/${prop}"].result
  })
  secret_data_wo_version = "1"
}
