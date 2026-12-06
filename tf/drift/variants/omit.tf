terraform {
  required_providers {
    aws = { source = "hashicorp/aws", version = "__AWS_PROVIDER_VERSION__" }
  }
}

provider "aws" {
  region                      = "us-east-1"
  access_key                  = "fake"
  secret_key                  = "fake"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
  endpoints { logs = "http://127.0.0.1:__PORT__" }
}

# retention_in_days omitted on dev_app: let the account policy own it
resource "aws_cloudwatch_log_group" "dev_app" {
  name = "/aws/containerinsights/dev-shop/application"
}

resource "aws_cloudwatch_log_group" "prod_cp" {
  name              = "/aws/eks/prod-shop/cluster"
  retention_in_days = 365
  lifecycle { ignore_changes = [retention_in_days] }
}
