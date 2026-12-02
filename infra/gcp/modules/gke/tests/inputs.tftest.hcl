# The module's input validation, offline (PT-138): mocked providers, plan only.
# Run: terraform init -backend=false && terraform test (CI's terraform job copies in
# infra/gcp/gke's lock file first, so the providers are the ones a run uses).

mock_provider "google" {
  source = "./tests/mocks"
}
mock_provider "random" {}

variables {
  project_id           = "pt-test"
  project_number       = "123456789012"
  region               = "us-west1"
  zone                 = "us-west1-a"
  run_id               = "r1"
  node_service_account = "gke-nodes@pt-test.iam.gserviceaccount.com"
}

# run_id names the cluster (platform-<run_id>, at most 40 characters) and labels everything.

run "run_id_two_characters" {
  command = plan
  variables {
    run_id = "r1"
  }
}

run "run_id_with_hyphens" {
  command = plan
  variables {
    run_id = "weekly-2026-12-01"
  }
}

run "run_id_thirty_one_characters" {
  command = plan
  variables {
    run_id = "a123456789012345678901234567890"
  }
}

run "run_id_one_character" {
  command = plan
  variables {
    run_id = "a"
  }
  expect_failures = [var.run_id]
}

run "run_id_thirty_two_characters" {
  command = plan
  variables {
    run_id = "a1234567890123456789012345678901"
  }
  expect_failures = [var.run_id]
}

run "run_id_starting_with_a_digit" {
  command = plan
  variables {
    run_id = "1weekly"
  }
  expect_failures = [var.run_id]
}

run "run_id_uppercase" {
  command = plan
  variables {
    run_id = "Weekly"
  }
  expect_failures = [var.run_id]
}

run "run_id_ending_with_a_hyphen" {
  command = plan
  variables {
    run_id = "weekly-"
  }
  expect_failures = [var.run_id]
}

run "run_id_underscore" {
  command = plan
  variables {
    run_id = "weekly_1"
  }
  expect_failures = [var.run_id]
}

# A generated secret names at least one property: one with none would be written empty.

run "generated_secret_with_properties" {
  command = plan
  variables {
    secret_stores     = { platform-reader = ["grafana-admin"] }
    generated_secrets = { grafana-admin = ["admin-user", "admin-password"] }
  }
}

run "generated_secret_without_properties" {
  command = plan
  variables {
    secret_stores     = { platform-reader = ["grafana-admin"] }
    generated_secrets = { grafana-admin = [] }
  }
  expect_failures = [var.generated_secrets]
}

# A secret belongs to one store: listed by two, it would be granted to only one (PT-145).

run "secret_under_one_store_each" {
  command = plan
  variables {
    secret_stores = { platform-reader = ["grafana-admin"], app-reader = ["app-db"] }
  }
}

run "secret_under_two_stores" {
  command = plan
  variables {
    secret_stores = { platform-reader = ["grafana-admin"], app-reader = ["grafana-admin", "app-db"] }
  }
  expect_failures = [var.secret_stores]
}
