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
}

# Floor for EKS control plane logs in prod clusters
resource "aws_cloudwatch_log_account_policy" "eks_prod_audit" {
  policy_name = "eks-prod-control-plane-365d"
  policy_type = "RETENTION_POLICY"
  policy_document = jsonencode({
    retentionInDays = 365
    enforcementMode = "RETROACTIVE"
  })
  selection_criteria = "LogGroupNamePrefix=\"/aws/eks/prod-\""
}
