variable "controller_principal_arn" {
  description = "Trusted single-host controller IAM principal allowed to assume the launch role."
  type        = string
}

variable "external_connector_arn" {
  description = "Approved unqualified connector ARN when using an external network."
  type        = string
  default     = null
  validation {
    condition     = var.external_connector_arn == null || can(regex("^arn:aws:lambda:eu-west-2:[0-9]{12}:network-connector:nc-[A-Za-z0-9-]+$", var.external_connector_arn))
    error_message = "Supply an unqualified London VPC connector ARN."
  }
}

locals {
  no_ingress_connector = "arn:aws:lambda:eu-west-2:aws:network-connector:aws-network-connector:NO_INGRESS"
  launch_connector     = var.create_isolated_network ? aws_lambdacore_network_connector.smoke[0].arn : var.external_connector_arn
}

resource "aws_iam_role" "launcher" {
  name = "${local.name}-launcher"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = var.controller_principal_arn }
      Action    = "sts:AssumeRole"
    }]
  })

  lifecycle {
    precondition {
      condition     = var.create_isolated_network || can(regex("^arn:aws:lambda:eu-west-2:${var.account_id}:network-connector:nc-[A-Za-z0-9-]+$", var.external_connector_arn))
      error_message = "Select the dedicated network or supply the approved same-account external connector."
    }
  }
}

resource "aws_iam_role_policy" "launcher" {
  role = aws_iam_role.launcher.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["lambda:RunMicrovm", "lambda:GetMicrovm", "lambda:TerminateMicrovm"]
        Resource = aws_lambdamicrovms_image.pilot.arn
      },
      {
        Effect    = "Allow"
        Action    = "lambda:ListMicrovms"
        Resource  = "*"
        Condition = { StringEquals = { "aws:RequestedRegion" = "eu-west-2" } }
      },
      {
        Effect   = "Allow"
        Action   = "lambda:PassNetworkConnector"
        Resource = [local.no_ingress_connector, local.launch_connector, "${coalesce(local.launch_connector, "invalid")}:*"]
      },
    ]
  })
}

output "launcher_role_arn" {
  value = aws_iam_role.launcher.arn
}

output "launch_connector_arn" {
  value = local.launch_connector
}
