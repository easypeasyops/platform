# The values of the secrets a run makes itself, as modules/gke's generated.tf: a random
# value per property, the secret's JSON. Never kept in the run's state (PT-141): each value
# is ephemeral and reaches Secrets Manager through the version's write-only attribute, so
# the state holds neither the values nor the JSON. A run writes each version once.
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

resource "aws_secretsmanager_secret_version" "generated" {
  for_each = var.generated_secrets

  secret_id = aws_secretsmanager_secret.this[each.key].id
  secret_string_wo = jsonencode({
    for prop in each.value : prop => ephemeral.random_password.generated["${each.key}/${prop}"].result
  })
  secret_string_wo_version = 1
}
