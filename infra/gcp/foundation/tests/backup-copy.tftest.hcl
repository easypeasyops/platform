# The databases' off-laptop copy (PT-350): who reaches the bucket, and how long it keeps
# what it holds, offline: a mocked provider, plan only. The bucket holds prod's data, and
# this repository is public, so a role a pull request's plan or CI could read it with is a
# leak nothing else would show.
# Run: terraform init -backend=false && terraform test

mock_provider "google" {
  mock_data "google_project" {
    defaults = { number = "123456789012" }
  }
}

variables {
  project_id           = "pt-test"
  billing_account      = "000000-000000-000000"
  region               = "us-west1" # platform.yaml's gcp.region in a real apply
  github_repository    = "example/platform"
  github_repository_id = "1"
}

run "who_reaches_the_copy" {
  command = plan

  # The whole policy, role by role: it is authoritative, so a member missing here has no
  # access and one added here has it.
  assert {
    condition = { for b in jsondecode(google_storage_bucket_iam_policy.backup_copy.policy_data).bindings : b.role => toset(b.members) } == {
      "roles/storage.legacyBucketOwner" = toset(["projectOwner:pt-test"])
      "roles/storage.legacyObjectOwner" = toset(["projectOwner:pt-test"])
      "roles/storage.objectCreator"     = toset(["serviceAccount:backup-copy-writer@pt-test.iam.gserviceaccount.com"])
      "roles/storage.objectViewer"      = toset(["serviceAccount:backup-copy-reader@pt-test.iam.gserviceaccount.com"])
      "roles/storage.legacyBucketReader" = toset([
        "serviceAccount:backup-copy-writer@pt-test.iam.gserviceaccount.com",
        "serviceAccount:backup-copy-reader@pt-test.iam.gserviceaccount.com",
        "serviceAccount:platform-ci@pt-test.iam.gserviceaccount.com",
        "serviceAccount:platform-ci-plan@pt-test.iam.gserviceaccount.com",
      ])
    }
    error_message = "Only the reader reads objects, the writer only adds and lists, and CI sees the bucket's settings: no projectViewer or projectEditor, which a new bucket grants by default."
  }
  assert {
    condition     = strcontains(google_project_iam_member.ci_buckets.condition[0].expression, "projects/_/buckets/pt-test-backup-copy/")
    error_message = "CI's storage admin on the project's buckets leaves out the copy, or a workflow on main could read and delete it."
  }
}

run "what_the_bucket_keeps" {
  command = plan

  assert {
    condition = (
      google_storage_bucket.backup_copy.uniform_bucket_level_access
      && google_storage_bucket.backup_copy.public_access_prevention == "enforced"
      && !google_storage_bucket.backup_copy.force_destroy
      && google_storage_bucket.backup_copy.soft_delete_policy[0].retention_duration_seconds == 604800
    )
    error_message = "Private, not deleted with its content by a destroy, and a deleted object can be brought back for 7 days."
  }
  assert {
    condition = { for r in google_storage_bucket.backup_copy.lifecycle_rule : one(r.action).type => one(r.condition).age } == {
      Delete                         = 90
      AbortIncompleteMultipartUpload = 1
    }
    error_message = "Copies expire after 90 days: far past the 7 days the local bucket keeps, and the time there is to restore after the laptop is lost."
  }
}
