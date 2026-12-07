# tflint in CI (ci.yml, terraform): Terraform's recommended rules and AWS's, without deep
# checks (they would call AWS). Renovate moves the plugin's version.
plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

plugin "aws" {
  enabled = true
  version = "0.50.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}
