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

# A dev cluster's Container Insights app logs, deliberately short
resource "aws_cloudwatch_log_group" "dev_app" {
  name              = "/aws/containerinsights/dev-shop/application"
  retention_in_days = 7
}

# A prod cluster's control plane log group, kept for a year
resource "aws_cloudwatch_log_group" "prod_cp" {
  name              = "/aws/eks/prod-shop/cluster"
  retention_in_days = 365
}
