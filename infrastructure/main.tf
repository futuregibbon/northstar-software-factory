terraform {
  required_version = ">= 1.5, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 6.63.0"
    }
  }
}

variable "account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Supply the approved 12-digit AWS account ID."
  }
}

variable "approved_package_sha256" {
  description = "SHA-256 of the ZIP independently reviewed for this lifecycle smoke test."
  type        = string
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.approved_package_sha256))
    error_message = "Supply the independently approved lowercase SHA-256."
  }
}

variable "package_publisher_arn" {
  description = "IAM role ARN of the trusted Terraform publisher and teardown identity."
  type        = string
  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$", var.package_publisher_arn))
    error_message = "Supply a trusted IAM role ARN."
  }
}

provider "aws" {
  region              = "eu-west-2"
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = { Project = "northstar-microvm-lifecycle" }
  }
}

locals {
  name         = "northstar-microvm-lifecycle"
  package_path = "${path.module}/image.zip"
  package_hash = filesha256(local.package_path)
  package_key  = "images/${local.package_hash}.zip"
}

resource "aws_s3_bucket" "packages" {
  bucket        = "${local.name}-${var.account_id}-eu-west-2"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "packages" {
  bucket                  = aws_s3_bucket.packages.id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "packages" {
  bucket = aws_s3_bucket.packages.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "packages" {
  bucket = aws_s3_bucket.packages.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "packages" {
  bucket = aws_s3_bucket.packages.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_policy" "tls" {
  bucket = aws_s3_bucket.packages.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.packages.arn, "${aws_s3_bucket.packages.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false", "aws:PrincipalIsAWSService" = "false" } }
      }, {
      Sid       = "RestrictPackageMutation"
      Effect    = "Deny"
      Principal = "*"
      Action    = ["s3:PutObject*", "s3:DeleteObject*", "s3:ReplicateObject", "s3:ReplicateDelete"]
      Resource  = "${aws_s3_bucket.packages.arn}/images/*"
      Condition = { ArnNotEquals = { "aws:PrincipalArn" = var.package_publisher_arn } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.packages]
}

resource "aws_s3_object" "image" {
  bucket             = aws_s3_bucket.packages.id
  key                = local.package_key
  content_base64     = filebase64(local.package_path)
  checksum_algorithm = "SHA256"

  lifecycle {
    precondition {
      condition     = local.package_hash == var.approved_package_sha256
      error_message = "The ZIP does not match the independently approved SHA-256."
    }
    postcondition {
      condition     = self.checksum_sha256 == filebase64sha256(local.package_path)
      error_message = "The S3 object checksum differs from the approved ZIP."
    }
  }
  content_type = "application/zip"
  depends_on = [
    aws_s3_bucket_ownership_controls.packages,
    aws_s3_bucket_policy.tls,
    aws_s3_bucket_server_side_encryption_configuration.packages,
    aws_s3_bucket_versioning.packages,
  ]
}

resource "aws_cloudwatch_log_group" "build" {
  name              = "/aws/lambda-microvms/${local.name}"
  retention_in_days = 7
}

resource "aws_iam_role" "build" {
  name = "${local.name}-build"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "build" {
  role = aws_iam_role.build.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${aws_s3_bucket.packages.arn}/${aws_s3_object.image.key}"
      },
      {
        Effect   = "Allow"
        Action   = "logs:CreateLogGroup"
        Resource = aws_cloudwatch_log_group.build.arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.build.arn}:log-stream:*"
      },
    ]
  })
}

resource "aws_lambdamicrovms_image" "pilot" {
  name               = local.name
  description        = "Northstar lifecycle smoke image, package SHA-256 ${local.package_hash}"
  base_image_arn     = "arn:aws:lambda:eu-west-2:aws:microvm-image:al2023-1"
  base_image_version = "4"
  build_role_arn     = aws_iam_role.build.arn

  cpu_configuration {
    architecture = "ARM_64"
  }

  code_artifact {
    uri = "s3://${aws_s3_object.image.bucket}/${aws_s3_object.image.key}"
  }

  depends_on = [aws_iam_role_policy.build]
}

output "image_arn" {
  value = aws_lambdamicrovms_image.pilot.arn
}

output "image_version" {
  value = aws_lambdamicrovms_image.pilot.image_version
}

output "package_sha256" {
  value = local.package_hash
}

output "package_s3_version_id" {
  value = aws_s3_object.image.version_id
}

output "package_s3_checksum_sha256" {
  value = aws_s3_object.image.checksum_sha256
}

output "package_s3_uri" {
  value = "s3://${aws_s3_object.image.bucket}/${aws_s3_object.image.key}"
}

output "build_log_group" {
  value = aws_cloudwatch_log_group.build.name
}
