mock_provider "aws" {}

override_resource {
  target          = aws_lambdamicrovms_image.pilot
  override_during = plan
  values          = { arn = "arn:aws:lambda:eu-west-2:123456789012:microvm-image:northstar-microvm-lifecycle" }
}

variables {
  account_id               = "123456789012"
  controller_principal_arn = "arn:aws:iam::123456789012:role/controller"
  package_publisher_arn    = "arn:aws:iam::123456789012:role/publisher"
  external_connector_arn   = "arn:aws:lambda:eu-west-2:123456789012:network-connector:nc-external"
  approved_package_sha256  = "8037c629d2cd7547ba3b0fcd4382dfc1342013944b648d649898ab0f7d2f616e"
}

run "external_connector_mode" {
  command = plan

  assert {
    condition = (
      one(aws_lambdamicrovms_image.pilot.cpu_configuration).architecture == "ARM_64" &&
      aws_s3_object.image.checksum_algorithm == "SHA256" &&
      !strcontains(aws_iam_role_policy.launcher.policy, "iam:PassRole") &&
      !strcontains(aws_iam_role_policy.launcher.policy, "lambda:ResumeMicrovm") &&
      !strcontains(aws_iam_role_policy.launcher.policy, "lambda:CreateMicrovmAuthToken")
    )
    error_message = "The image and launcher must retain their CPU, upload and permission controls."
  }

  assert {
    condition     = length(aws_lambdacore_network_connector.smoke) == 0 && length(aws_vpc.smoke) == 0
    error_message = "The dedicated network must be opt-in."
  }
}

run "dedicated_network_mode" {
  command = plan

  variables {
    create_isolated_network = true
  }

  assert {
    condition = (
      !aws_vpc.smoke[0].enable_dns_support &&
      !aws_vpc.smoke[0].enable_dns_hostnames &&
      !aws_subnet.smoke[0].map_public_ip_on_launch &&
      !aws_subnet.smoke[0].assign_ipv6_address_on_creation &&
      !aws_subnet.smoke[0].enable_dns64 &&
      length(aws_security_group.smoke[0].ingress) == 0 &&
      length(aws_security_group.smoke[0].egress) == 0 &&
      length(aws_route_table.smoke[0].route) == 0 &&
      length(aws_lambdacore_network_connector.smoke) == 1
    )
    error_message = "The private subnet, default-deny security group, local-only routing and connector must be planned."
  }
}

run "package_mismatch_fails" {
  command = plan

  variables {
    approved_package_sha256 = "0000000000000000000000000000000000000000000000000000000000000000"
  }

  expect_failures = [aws_s3_object.image]
}

run "cross_account_connector_fails" {
  command = plan

  variables {
    external_connector_arn = "arn:aws:lambda:eu-west-2:000000000000:network-connector:nc-external"
  }

  expect_failures = [aws_iam_role.launcher]
}
