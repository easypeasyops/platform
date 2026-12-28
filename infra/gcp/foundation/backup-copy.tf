# The databases' backups, a second copy off the laptop (PT-350): the laptop cluster copies
# its bucket here, so losing the laptop's disk doesn't lose prod's
# databases with their backups. It holds prod's data. Google encrypts it at rest with its
# own keys, as every bucket.
locals {
  backup_copy_bucket = "${var.project_id}-backup-copy"
  backup_copy_roles = {
    # The owner, as on any bucket: a restore onto a new laptop starts from their login.
    "roles/storage.legacyBucketOwner" = ["projectOwner:${var.project_id}"]
    "roles/storage.legacyObjectOwner" = ["projectOwner:${var.project_id}"]
    # The copy job adds objects. It can't read, delete or overwrite one: overwriting takes
    # storage.objects.delete.
    "roles/storage.objectCreator" = [local.backup_copy_writer]
    # The restore drill reads them.
    "roles/storage.objectViewer" = [local.backup_copy_reader]
    # The bucket's settings and its objects' names, not their content: the copy job lists
    # what is there already, Barman checks that the bucket exists, and CI plans this file.
    "roles/storage.legacyBucketReader" = [
      local.backup_copy_writer,
      local.backup_copy_reader,
      "serviceAccount:${google_service_account.ci.account_id}@${var.project_id}.iam.gserviceaccount.com",
      "serviceAccount:${google_service_account.ci_plan.account_id}@${var.project_id}.iam.gserviceaccount.com",
    ]
  }
  backup_copy_writer = "serviceAccount:${google_service_account.backup_copy["writer"].account_id}@${var.project_id}.iam.gserviceaccount.com"
  backup_copy_reader = "serviceAccount:${google_service_account.backup_copy["reader"].account_id}@${var.project_id}.iam.gserviceaccount.com"
}

resource "google_storage_bucket" "backup_copy" {
  name     = local.backup_copy_bucket
  location = var.region
  labels   = { purpose = "backup-copy" } # its cost, in the billing export (RUNBOOK.md)

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false # a destroy fails while it holds backups

  # A copy is deleted by its age alone, whether or not newer ones arrive: 90 days is also how
  # long there is to restore once the laptop is gone. The local bucket keeps 7 days, so
  # nothing expires here that is still there.
  lifecycle_rule {
    condition {
      age = 90
    }
    action {
      type = "Delete"
    }
  }

  # The parts of an upload the laptop slept through, billed until they go.
  lifecycle_rule {
    condition {
      age = 1
    }
    action {
      type = "AbortIncompleteMultipartUpload"
    }
  }

  # A deleted object can be brought back for 7 days, the owner's own mistakes included.
  soft_delete_policy {
    retention_duration_seconds = 604800
  }

  depends_on = [google_project_service.this]
}

# The whole policy, not single grants: a new bucket also lets the project's Viewers read its
# objects and its Editors delete them. platform-ci-plan is a Viewer (ci-plan.tf), and a pull
# request runs as it.
resource "google_storage_bucket_iam_policy" "backup_copy" {
  bucket = google_storage_bucket.backup_copy.name
  policy_data = jsonencode({
    bindings = [for role, members in local.backup_copy_roles : { role = role, members = sort(members) }]
  })
}

# Their keys are made by hand, when the copy job is turned on: one made here would be in the
# state, which CI reads. Keys, not workload identity: Google would have to trust the kind
# cluster's own token signer, which every rebuild replaces.
resource "google_service_account" "backup_copy" {
  for_each = {
    writer = "The laptop cluster's backup copy job: adds objects to the copy (PT-350)"
    reader = "The laptop cluster's restore drill from the copy: reads it (PT-350)"
  }

  account_id   = "backup-copy-${each.key}"
  display_name = "Backup copy ${each.key}"
  description  = each.value

  # The IAM API is turned on in the same apply (apis.tf).
  depends_on = [google_project_service.this]
}
