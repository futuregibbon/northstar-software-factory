variable "create_isolated_network" {
  description = "Create a dedicated London network and egress connector for the smoke test."
  type        = bool
  default     = false
}

resource "aws_vpc" "smoke" {
  count = var.create_isolated_network ? 1 : 0

  cidr_block                       = "10.240.0.0/24"
  enable_dns_support               = false
  enable_dns_hostnames             = false
  assign_generated_ipv6_cidr_block = false
  tags                             = { Name = "${local.name}-isolated" }
}

resource "aws_subnet" "smoke" {
  count = var.create_isolated_network ? 1 : 0

  vpc_id                          = aws_vpc.smoke[count.index].id
  cidr_block                      = "10.240.0.0/28"
  map_public_ip_on_launch         = false
  assign_ipv6_address_on_creation = false
  enable_dns64                    = false
  tags                            = { Name = "${local.name}-private" }
}

resource "aws_route_table" "smoke" {
  count = var.create_isolated_network ? 1 : 0

  vpc_id = aws_vpc.smoke[count.index].id
  route  = []
  tags   = { Name = "${local.name}-local-only" }
}

resource "aws_route_table_association" "smoke" {
  count = var.create_isolated_network ? 1 : 0

  subnet_id      = aws_subnet.smoke[count.index].id
  route_table_id = aws_route_table.smoke[count.index].id
}

resource "aws_security_group" "smoke" {
  count = var.create_isolated_network ? 1 : 0

  name        = "${local.name}-deny"
  description = "Deny inbound and outbound traffic for the smoke connector"
  vpc_id      = aws_vpc.smoke[count.index].id
  ingress     = []
  egress      = []
}

resource "aws_iam_role" "connector" {
  count = var.create_isolated_network ? 1 : 0

  name = "${local.name}-connector"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "network-connectors.lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "connector" {
  count = var.create_isolated_network ? 1 : 0

  role = aws_iam_role.connector[count.index].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = "ec2:CreateNetworkInterface"
        Resource = [
          "arn:aws:ec2:eu-west-2:${var.account_id}:network-interface/*",
          aws_subnet.smoke[count.index].arn,
          aws_security_group.smoke[count.index].arn,
        ]
      },
      {
        Effect   = "Allow"
        Action   = "ec2:CreateTags"
        Resource = "arn:aws:ec2:eu-west-2:${var.account_id}:network-interface/*"
        Condition = {
          StringEquals = {
            "ec2:ManagedResourceOperator" = "network-connectors.lambda.amazonaws.com"
          }
        }
      },
    ]
  })
}

resource "aws_lambdacore_network_connector" "smoke" {
  count = var.create_isolated_network ? 1 : 0

  name          = "${local.name}-isolated"
  operator_role = aws_iam_role.connector[count.index].arn

  configuration {
    vpc_egress_configuration {
      associated_compute_resource_types = ["MicroVm"]
      network_protocol                  = "IPv4"
      subnet_ids                        = [aws_subnet.smoke[count.index].id]
      security_group_ids                = [aws_security_group.smoke[count.index].id]
    }
  }

  depends_on = [aws_route_table_association.smoke, aws_iam_role_policy.connector]
}

output "isolated_connector_arn" {
  description = "Connector ARN for looking up its approved version before launch."
  value       = one(aws_lambdacore_network_connector.smoke[*].arn)
}
