# Input validation tests. They run `terraform plan` against a mocked AWS
# provider, so they need no credentials and create nothing:
#   terraform -chdir=infra/foundation test

mock_provider "aws" {
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }

  mock_data "aws_availability_zones" {
    defaults = {
      names    = ["us-east-1a", "us-east-1b", "us-east-1c"]
      zone_ids = ["use1-az1", "use1-az2", "use1-az4"]
    }
  }

  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
    }
  }

  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }
  }
}

variables {
  name                         = "example-cell"
  region                       = "us-east-1"
  endpoint_public_access_cidrs = ["203.0.113.0/24"]
}

run "system_node_launch_template_tags_instances_and_volumes" {
  command = plan

  # Amazon EKS managed node group tags do not propagate to the node
  # group's own instances or volumes (Amazon EKS User Guide); this layer's
  # launch template tags both directly instead (eks.tf), so the budget
  # guardrail's (issue #95) cost_filter can see the system node group's
  # own spend, not only the fixed-cost resources default_tags reaches on
  # its own.
  variables {
    tags = { "distai-platform/cell" = "example-cell" }
  }

  assert {
    condition = length([
      for ts in aws_launch_template.system_node.tag_specifications :
      true if ts.resource_type == "instance" && lookup(ts.tags, "distai-platform/cell", null) == "example-cell"
    ]) == 1
    error_message = "the system node launch template must tag instances with distai-platform/cell = var.name."
  }

  assert {
    condition = length([
      for ts in aws_launch_template.system_node.tag_specifications :
      true if ts.resource_type == "volume" && lookup(ts.tags, "distai-platform/cell", null) == "example-cell"
    ]) == 1
    error_message = "the system node launch template must tag volumes with distai-platform/cell = var.name."
  }
}

run "system_node_launch_template_tag_specifications_never_empty" {
  command = plan

  # var.tags defaults to {} here (not overridden): each tag_specifications
  # block must still carry at least one tag (its own Name), since the EC2
  # API rejects a TagSpecification with zero tags. merge() in eks.tf must
  # never send var.tags alone.
  assert {
    condition = alltrue([
      for ts in aws_launch_template.system_node.tag_specifications :
      length(ts.tags) > 0
    ])
    error_message = "every tag_specifications block must carry at least one tag even when var.tags is {}."
  }

  assert {
    condition = length([
      for ts in aws_launch_template.system_node.tag_specifications :
      true if ts.resource_type == "instance" && lookup(ts.tags, "Name", null) == "example-cell-system-node"
    ]) == 1
    error_message = "the instance tag_specifications must carry its own Name tag regardless of var.tags."
  }
}

run "argocd_accepts_all_three_roles" {
  command = plan

  variables {
    argocd = {
      idc_instance_arn = "arn:aws:sso:::instance/ssoins-0123456789abcdef"
      idc_region       = "us-east-1"
      role_mappings = [
        { role = "ADMIN", group_ids = ["admins"] },
        { role = "EDITOR", group_ids = ["team-a"] },
        { role = "VIEWER", group_ids = ["team-b", "team-c"] },
      ]
    }
  }
}

run "argocd_rejects_unknown_role" {
  command = plan

  variables {
    argocd = {
      idc_instance_arn = "arn:aws:sso:::instance/ssoins-0123456789abcdef"
      idc_region       = "us-east-1"
      role_mappings    = [{ role = "OWNER", group_ids = ["admins"] }]
    }
  }

  expect_failures = [var.argocd]
}

run "argocd_rejects_empty_group_ids" {
  command = plan

  variables {
    argocd = {
      idc_instance_arn = "arn:aws:sso:::instance/ssoins-0123456789abcdef"
      idc_region       = "us-east-1"
      role_mappings    = [{ role = "ADMIN", group_ids = [] }]
    }
  }

  expect_failures = [var.argocd]
}

run "argocd_rejects_duplicate_role" {
  command = plan

  variables {
    argocd = {
      idc_instance_arn = "arn:aws:sso:::instance/ssoins-0123456789abcdef"
      idc_region       = "us-east-1"
      role_mappings = [
        { role = "ADMIN", group_ids = ["admins"] },
        { role = "ADMIN", group_ids = ["more-admins"] },
      ]
    }
  }

  expect_failures = [var.argocd]
}

run "argocd_rejects_no_role_mappings" {
  command = plan

  variables {
    argocd = {
      idc_instance_arn = "arn:aws:sso:::instance/ssoins-0123456789abcdef"
      idc_region       = "us-east-1"
      role_mappings    = []
    }
  }

  expect_failures = [var.argocd]
}

run "endpoint_rejects_wide_cidrs" {
  command = plan

  variables {
    endpoint_public_access_cidrs = ["0.0.0.0/1", "128.0.0.0/1"]
  }

  expect_failures = [var.endpoint_public_access_cidrs]
}

run "endpoint_rejects_empty_list" {
  command = plan

  variables {
    endpoint_public_access_cidrs = []
  }

  expect_failures = [var.endpoint_public_access_cidrs]
}

run "system_node_group_rejects_graviton_instance_types" {
  command = plan

  variables {
    system_node_group = {
      instance_types = ["m7i.large", "m7g.large"]
    }
  }

  expect_failures = [var.system_node_group]
}

run "budget_limit_usd_null_creates_no_budget_resources" {
  command = plan

  variables {
    budget_limit_usd           = null
    budget_notification_emails = ["admin@example.com"]
  }

  assert {
    condition     = length(aws_budgets_budget.cell) == 0
    error_message = "budget_limit_usd = null must create no aws_budgets_budget."
  }

  assert {
    condition     = length(aws_sns_topic.budget_alerts) == 0
    error_message = "budget_limit_usd = null must create no aws_sns_topic."
  }

  assert {
    condition     = length(aws_sns_topic_policy.budget_alerts) == 0
    error_message = "budget_limit_usd = null must create no aws_sns_topic_policy."
  }

  # A non-empty budget_notification_emails must not matter when the feature
  # itself is off: the for_each gate, not just the count gate, must see null.
  assert {
    condition     = length(aws_sns_topic_subscription.budget_alert_email) == 0
    error_message = "budget_limit_usd = null must create no subscription even when budget_notification_emails is non-empty."
  }
}

run "budget_limit_usd_accepts_a_positive_amount" {
  command = plan

  variables {
    budget_limit_usd           = 10
    budget_notification_emails = ["admin@example.com"]
    tags                       = { "distai-platform/cell" = "example-cell" }
  }

  assert {
    condition     = length(aws_budgets_budget.cell) == 1
    error_message = "budget_limit_usd = 10 must create exactly one aws_budgets_budget."
  }

  assert {
    condition     = length(aws_sns_topic.budget_alerts) == 1
    error_message = "budget_limit_usd = 10 must create exactly one aws_sns_topic."
  }

  assert {
    condition     = length(aws_sns_topic_policy.budget_alerts) == 1
    error_message = "budget_limit_usd = 10 must create exactly one aws_sns_topic_policy granting budgets.amazonaws.com publish access."
  }

  assert {
    condition     = length(aws_sns_topic_subscription.budget_alert_email) == 1
    error_message = "one address in budget_notification_emails must create exactly one subscription."
  }

  assert {
    condition     = aws_budgets_budget.cell[0].limit_amount == "10" && aws_budgets_budget.cell[0].limit_unit == "USD" && aws_budgets_budget.cell[0].time_unit == "MONTHLY"
    error_message = "the budget must track budget_limit_usd in USD, MONTHLY."
  }

  # Both notification blocks (80% and 100%, ACTUAL, GREATER_THAN, pointed at
  # this cell's own topic) must exist; cost_filter is a set of objects
  # (aws_budgets_budget's own schema), so its elements have no addressable
  # index -- a for expression with an if clause finds each one instead.
  # subscriber_sns_topic_arns is not asserted here: it depends on
  # aws_sns_topic.budget_alerts[0].arn, a computed value the mocked
  # provider leaves unknown at plan time (Terraform test's own "Unknown
  # condition value" error on a set-typed block when any element depends
  # on an unknown value), so only a real apply (issue #95 PR Test Results)
  # can confirm that link; the HCL below has only one place that sets
  # subscriber_sns_topic_arns per block, so there is nothing else it could
  # resolve to.
  assert {
    condition = length([
      for n in aws_budgets_budget.cell[0].notification :
      true if n.threshold == 80 && n.threshold_type == "PERCENTAGE" && n.notification_type == "ACTUAL" && n.comparison_operator == "GREATER_THAN"
    ]) == 1
    error_message = "the budget must have an 80% ACTUAL GREATER_THAN notification."
  }

  assert {
    condition = length([
      for n in aws_budgets_budget.cell[0].notification :
      true if n.threshold == 100 && n.threshold_type == "PERCENTAGE" && n.notification_type == "ACTUAL" && n.comparison_operator == "GREATER_THAN"
    ]) == 1
    error_message = "the budget must have a 100% ACTUAL GREATER_THAN notification."
  }

  # Regression check for a real bug an actual apply caught (issue #95 PR): an
  # HCL template literal for this value rendered the literal text
  # "${var.name}" instead of interpolating the cell name, because a literal
  # "$" immediately followed by "{" is HCL's own escape for a literal "${".
  assert {
    condition = length([
      for cf in aws_budgets_budget.cell[0].cost_filter :
      true if cf.name == "TagKeyValue" && contains(cf.values, "user:distai-platform/cell$example-cell")
    ]) == 1
    error_message = "cost_filter TagKeyValue must interpolate var.name after the literal \"user:distai-platform/cell$\" prefix, not render \"$${var.name}\" literally."
  }
}

run "budget_limit_usd_with_no_subscribers_still_creates_topic_and_budget" {
  command = plan

  # budget_notification_emails left at its default ([]): an admin may still
  # want the budget and its topic created, to add a subscriber from the
  # console later.
  variables {
    budget_limit_usd = 10
    tags             = { "distai-platform/cell" = "example-cell" }
  }

  assert {
    condition     = length(aws_budgets_budget.cell) == 1
    error_message = "budget_limit_usd = 10 must create exactly one aws_budgets_budget even with no subscribers."
  }

  assert {
    condition     = length(aws_sns_topic.budget_alerts) == 1
    error_message = "budget_limit_usd = 10 must create exactly one aws_sns_topic even with no subscribers."
  }

  assert {
    condition     = length(aws_sns_topic_subscription.budget_alert_email) == 0
    error_message = "an empty budget_notification_emails must create zero subscriptions, not fail."
  }
}

run "budget_limit_usd_rejects_a_missing_cell_tag" {
  command = plan

  # var.tags here does not carry distai-platform/cell at all (the default
  # tags = {}): the precondition on aws_budgets_budget.cell must catch this
  # at plan time, since cost_filter would otherwise silently match nothing.
  variables {
    budget_limit_usd = 10
  }

  expect_failures = [aws_budgets_budget.cell[0]]
}

run "budget_limit_usd_rejects_a_cell_tag_mismatch" {
  command = plan

  # var.tags here does carry the key, but with a different cell's own name
  # as the value: the precondition must still catch this, not only the
  # key's absence.
  variables {
    budget_limit_usd = 10
    tags             = { "distai-platform/cell" = "some-other-cell" }
  }

  expect_failures = [aws_budgets_budget.cell[0]]
}

run "budget_limit_usd_rejects_zero" {
  command = plan

  variables {
    budget_limit_usd = 0
  }

  expect_failures = [var.budget_limit_usd]
}

run "budget_limit_usd_rejects_negative" {
  command = plan

  variables {
    budget_limit_usd = -5
  }

  expect_failures = [var.budget_limit_usd]
}

run "budget_notification_emails_rejects_malformed_address" {
  command = plan

  variables {
    budget_limit_usd           = 10
    budget_notification_emails = ["not-an-email"]
    tags                       = { "distai-platform/cell" = "example-cell" }
  }

  expect_failures = [var.budget_notification_emails]
}

run "budget_notification_emails_rejects_duplicates" {
  command = plan

  variables {
    budget_limit_usd           = 10
    budget_notification_emails = ["admin@example.com", "admin@example.com"]
    tags                       = { "distai-platform/cell" = "example-cell" }
  }

  expect_failures = [var.budget_notification_emails]
}

# shared_fsx_lustre (#18): a review round found this file had no coverage at
# all for these validations - not real-machine (only SCRATCH_2/1200/null was
# ever exercised on a real cluster, see this PR's own Test Results) and not
# even a mocked-provider plan here. Added directly against the FSx for
# Lustre User Guide's own constraints each validation's own comment in
# variables.tf already cites.

run "shared_fsx_lustre_rejects_unknown_deployment_type" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "SCRATCH_3" }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_scratch1_accepts_its_own_anchor_values" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "SCRATCH_1", storage_capacity_gib = 7200 }
  }
}

run "shared_fsx_lustre_scratch1_accepts_1200" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "SCRATCH_1", storage_capacity_gib = 1200 }
  }
}

run "shared_fsx_lustre_scratch1_accepts_2400" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "SCRATCH_1", storage_capacity_gib = 2400 }
  }
}

run "shared_fsx_lustre_scratch1_rejects_a_throughput_value" {
  command = plan

  variables {
    # per_unit_storage_throughput does not apply to SCRATCH_1 either; the
    # validation requires it be left null for both SCRATCH_1 and
    # SCRATCH_2, not only SCRATCH_2 (the only branch the earlier form of
    # this test file exercised).
    shared_fsx_lustre = { deployment_type = "SCRATCH_1", per_unit_storage_throughput = 50 }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_scratch1_rejects_a_scratch2_only_value" {
  command = plan

  variables {
    # 4800 is a valid SCRATCH_2/PERSISTENT multiple of 2400, but not 1200,
    # 2400, or a multiple of 3600 - the SCRATCH_1 branch this value is
    # evaluated against.
    shared_fsx_lustre = { deployment_type = "SCRATCH_1", storage_capacity_gib = 4800 }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_scratch2_accepts_a_multiple_of_2400" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "SCRATCH_2", storage_capacity_gib = 4800 }
  }
}

run "shared_fsx_lustre_scratch2_rejects_a_scratch1_only_value" {
  command = plan

  variables {
    # 3600 is a valid SCRATCH_1 multiple, but not 1200 or a multiple of
    # 2400 - the SCRATCH_2/PERSISTENT_1/PERSISTENT_2 branch this value is
    # evaluated against.
    shared_fsx_lustre = { deployment_type = "SCRATCH_2", storage_capacity_gib = 3600 }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_persistent1_accepts_its_own_throughput_set" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "PERSISTENT_1", per_unit_storage_throughput = 100 }
  }
}

run "shared_fsx_lustre_persistent1_rejects_a_persistent2_only_throughput" {
  command = plan

  variables {
    # 250 is valid for PERSISTENT_2, not in PERSISTENT_1's own set
    # (50, 100, 200).
    shared_fsx_lustre = { deployment_type = "PERSISTENT_1", per_unit_storage_throughput = 250 }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_persistent1_rejects_missing_throughput" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "PERSISTENT_1" }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_persistent2_rejects_missing_throughput" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "PERSISTENT_2" }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_persistent2_accepts_its_own_throughput_set" {
  command = plan

  variables {
    shared_fsx_lustre = { deployment_type = "PERSISTENT_2", per_unit_storage_throughput = 1000 }
  }
}

run "shared_fsx_lustre_persistent2_rejects_a_persistent1_only_throughput" {
  command = plan

  variables {
    # 200 is valid for PERSISTENT_1, not in PERSISTENT_2's own set
    # (125, 250, 500, 1000).
    shared_fsx_lustre = { deployment_type = "PERSISTENT_2", per_unit_storage_throughput = 200 }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_scratch_types_reject_a_throughput_value" {
  command = plan

  variables {
    # per_unit_storage_throughput does not apply to SCRATCH_1/SCRATCH_2 at
    # all; the validation requires it be left null for both.
    shared_fsx_lustre = { deployment_type = "SCRATCH_2", per_unit_storage_throughput = 125 }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_rejects_capacity_below_the_minimum" {
  command = plan

  variables {
    # 600 is below every deployment type's own minimum (1200) and is not
    # 1200, 2400, nor a multiple of 3600/2400 for any branch.
    shared_fsx_lustre = { deployment_type = "SCRATCH_2", storage_capacity_gib = 600 }
  }

  expect_failures = [var.shared_fsx_lustre]
}

run "shared_fsx_lustre_null_creates_nothing_and_needs_no_validation" {
  command = plan

  variables {
    shared_fsx_lustre = null
  }
}

run "restricted_account_inputs_default_to_previous_behaviour" {
  command = plan

  assert {
    condition = alltrue([
      for r in [
        aws_iam_role.cluster,
        aws_iam_role.vpc_cni,
        aws_iam_role.system_node,
        aws_iam_role.karpenter_node,
        aws_iam_role.karpenter_controller,
      ] : r.path == "/" && r.permissions_boundary == null
    ])
    error_message = "By default every role must be at path \"/\" with no permissions boundary."
  }

  assert {
    condition     = length(aws_default_security_group.this) == 1
    error_message = "The default security group must be managed by default."
  }

  assert {
    condition     = length(aws_eks_node_group.worker) == 0 && length(aws_launch_template.worker_node) == 0
    error_message = "No worker node group may be created by default."
  }
}

run "iam_path_and_boundary_reach_every_role_and_policy" {
  command = plan

  variables {
    iam_path                 = "/platform/"
    permissions_boundary_arn = "arn:aws:iam::111122223333:policy/platform-boundary"
    shared_fsx_lustre        = {}
    argocd = {
      idc_instance_arn = "arn:aws:sso:::instance/ssoins-1234567890abcdef"
      idc_region       = "us-east-1"
      role_mappings    = [{ role = "ADMIN", group_ids = ["example-group"] }]
    }
  }

  assert {
    condition = alltrue([
      for r in [
        aws_iam_role.cluster,
        aws_iam_role.vpc_cni,
        aws_iam_role.system_node,
        aws_iam_role.karpenter_node,
        aws_iam_role.karpenter_controller,
        aws_iam_role.argocd[0],
        aws_iam_role.fsx_csi_driver[0],
      ] : r.path == "/platform/" && r.permissions_boundary == "arn:aws:iam::111122223333:policy/platform-boundary"
    ])
    error_message = "Every role must carry iam_path and permissions_boundary_arn."
  }

  assert {
    condition     = alltrue([for p in aws_iam_policy.karpenter_controller : p.path == "/platform/"])
    error_message = "Every managed policy must carry iam_path."
  }
}

run "rejects_iam_path_without_trailing_slash" {
  command = plan

  variables {
    iam_path = "/platform"
  }

  expect_failures = [var.iam_path]
}

run "rejects_permissions_boundary_that_is_not_a_policy_arn" {
  command = plan

  variables {
    permissions_boundary_arn = "arn:aws:iam::111122223333:role/platform-boundary"
  }

  expect_failures = [var.permissions_boundary_arn]
}

run "default_security_group_can_be_left_unmanaged" {
  command = plan

  variables {
    manage_default_security_group = false
  }

  assert {
    condition     = length(aws_default_security_group.this) == 0
    error_message = "manage_default_security_group = false must create no aws_default_security_group."
  }
}

run "service_ipv4_cidr_is_passed_to_the_cluster" {
  command = plan

  variables {
    service_ipv4_cidr = "172.20.0.0/16"
  }

  assert {
    condition     = aws_eks_cluster.this.kubernetes_network_config[0].service_ipv4_cidr == "172.20.0.0/16"
    error_message = "service_ipv4_cidr must reach the cluster's kubernetes_network_config."
  }
}

run "rejects_public_service_ipv4_cidr" {
  command = plan

  variables {
    service_ipv4_cidr = "100.64.0.0/16"
  }

  expect_failures = [var.service_ipv4_cidr]
}

run "rejects_service_ipv4_cidr_overlapping_the_vpc" {
  command = plan

  variables {
    service_ipv4_cidr = "10.0.128.0/20"
  }

  expect_failures = [aws_eks_cluster.this]
}

run "spot_worker_node_group_is_untainted" {
  command = plan

  variables {
    worker_node_group = {
      instance_types = ["m7i.large", "m6i.large"]
      capacity_type  = "SPOT"
      desired_size   = 2
      max_size       = 3
    }
  }

  assert {
    condition = (
      aws_eks_node_group.worker[0].capacity_type == "SPOT" &&
      length(aws_eks_node_group.worker[0].taint) == 0 &&
      aws_eks_node_group.worker[0].scaling_config[0].min_size == 2 &&
      aws_eks_node_group.worker[0].scaling_config[0].desired_size == 2 &&
      aws_eks_node_group.worker[0].scaling_config[0].max_size == 3
    )
    error_message = "The worker node group must be untainted and follow the declared capacity type and sizes."
  }
}

run "rejects_unknown_worker_capacity_type" {
  command = plan

  variables {
    worker_node_group = { capacity_type = "CAPACITY_BLOCK" }
  }

  expect_failures = [var.worker_node_group]
}

run "rejects_graviton_worker_instance_type" {
  command = plan

  variables {
    worker_node_group = { instance_types = ["m7g.large"] }
  }

  expect_failures = [var.worker_node_group]
}

run "rejects_worker_sizes_out_of_order" {
  command = plan

  variables {
    worker_node_group = { desired_size = 1, min_size = 2 }
  }

  expect_failures = [var.worker_node_group]
}
