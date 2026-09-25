############################################################
# 1. Create Application Vault Namespace
############################################################

resource "vault_namespace" "application" {
  provider = vault.tfe_sysadmin
  for_each = local.vault_application_namespaces
  path = each.value.namespace
}


import {
  to = vault_namespace.application["eks-ptp-nv-dev-1-devusdev"]
  id = "devusdev"
}

############################################################
# 2. Enable JWT Authentication in Application Namespaces
#
# Result:
#
# <root>/dwlprd1/auth/eks-ptp-nv-prd-1
############################################################

resource "vault_jwt_auth_backend" "application" {
  provider = vault.tfe_sysadmin
  for_each = local.vault_application_jwt_namespaces

  namespace = format(
    "%s/%s",
    var.tfe_hcv_sysadmin_root_namespace,
    vault_namespace.application[each.key].path
  )

  path = each.value.jwt_mount_path
  type = "jwt"

  description = format(
    "JWT authentication for EKS cluster %s",
    each.value.cluster_name
  )

  oidc_discovery_url = module.eks[each.value.cluster_name].clusters[each.value.cluster_name].cluster_oidc_issuer
  bound_issuer = module.eks[each.value.cluster_name].clusters[each.value.cluster_name].cluster_oidc_issuer

  tune {
    default_lease_ttl = format(
      "%ss",
      each.value.default_lease_ttl_seconds
    )

    max_lease_ttl = format(
      "%ss",
      each.value.max_lease_ttl_seconds
    )
  }
}



############################################################
# 3. Enable KV Engine in Application Namespaces
#
# Result:
#
# <root>/dwlprd1/kv
############################################################

resource "vault_mount" "application_kv" {
  provider = vault.tfe_sysadmin
  for_each = local.vault_application_kv_namespaces

  namespace = format(
    "%s/%s",
    var.tfe_hcv_sysadmin_root_namespace,
    vault_namespace.application[each.key].path
  )
  path = each.value.kv_mount_path
  type = "kv"

  description = format(
    "Application KV version %s secrets for %s",
    each.value.kv_engine_version,
    each.value.namespace
  )

  options = {
    version = tostring(
      each.value.kv_engine_version
    )
  }

  default_lease_ttl_seconds = (
    each.value.default_lease_ttl_seconds
  )

  max_lease_ttl_seconds = (
    each.value.max_lease_ttl_seconds
  )
}

import {
  to = vault_mount.application_kv["eks-ptp-nv-dev-1-devusdev"]
  id = "kv"
}

############################################################
# 4. Create Application KV Read Policies
#
# KV v2 requires:
#
# kv/data/*     for secret value reads
# kv/metadata/* for listing and metadata reads
############################################################

resource "vault_policy" "application_kv_read" {
  provider = vault.tfe_sysadmin
  for_each = local.vault_application_kv_namespaces
  namespace = format(
    "%s/%s",
    var.tfe_hcv_sysadmin_root_namespace,
    vault_namespace.application[each.key].path
  )

  name = each.value.policy_name

  policy = <<-EOT
    # Read secret values from the application KV v2 engine.
    path "${each.value.kv_mount_path}/data/*" {
      capabilities = ["read"]
    }

    # Read and list the KV root metadata.
    path "${each.value.kv_mount_path}/metadata" {
      capabilities = ["read", "list"]
    }

    # Read and list nested KV metadata paths.
    path "${each.value.kv_mount_path}/metadata/*" {
      capabilities = ["read", "list"]
    }
  EOT
}

############################################################
# 5. Create Application JWT Roles
############################################################

resource "vault_jwt_auth_backend_role" "application" {
  provider = vault.tfe_sysadmin
  for_each = local.vault_application_jwt_kv_namespaces

  namespace = format(
    "%s/%s",
    var.tfe_hcv_sysadmin_root_namespace,
    vault_namespace.application[each.key].path
  )

  backend = vault_jwt_auth_backend.application[
    each.key
  ].path

  role_name = each.value.jwt_role_name
  role_type = "jwt"

  ##########################################################
  # Identity claim
  ##########################################################

  user_claim = "sub"

  user_claim_json_pointer = false

  ##########################################################
  # Token audience
  ##########################################################

  bound_audiences = each.value.jwt_audiences

  ##########################################################
  # Kubernetes restrictions
  ##########################################################

  bound_claims_type         = "glob"

  bound_claims = {
    "/kubernetes.io/namespace" = (
      each.value.kubernetes_namespace
    )

    "/kubernetes.io/serviceaccount/name" = (
      each.value.kubernetes_service_account
    )
  }

  ##########################################################
  # Vault token settings
  ##########################################################

  token_policies = [
    vault_policy.application_kv_read[
      each.key
    ].name
  ]

  token_ttl = (
    each.value.default_lease_ttl_seconds
  )

  token_max_ttl = (
    each.value.max_lease_ttl_seconds
  )

  token_type = "service"
}

############################################################
# 7. Enable JWT Authentication in Existing Common Namespace
#
# Result:
#
# <root>/multi_client/auth/eks-ptp-nv-prd-1
############################################################

resource "vault_jwt_auth_backend" "common" {
  provider = vault.tfe_sysadmin
  for_each = local.vault_common_jwt_namespaces

  /*
    Relative to the provider's configured root namespace.
  */

  namespace = format(
    "%s/%s",
    var.tfe_hcv_sysadmin_root_namespace,
    each.value.namespace
  )

  path = each.value.jwt_mount_path
  type = "jwt"

  description = format(
    "Common JWT authentication for EKS cluster %s",
    each.value.cluster_name
  )

  oidc_discovery_url = module.eks[each.value.cluster_name].clusters[each.value.cluster_name].cluster_oidc_issuer
  bound_issuer = module.eks[each.value.cluster_name].clusters[each.value.cluster_name].cluster_oidc_issuer

  tune {
    default_lease_ttl = format(
      "%ss",
      each.value.default_lease_ttl_seconds
    )

    max_lease_ttl = format(
      "%ss",
      each.value.max_lease_ttl_seconds
    )
  }
}

############################################################
# 8. Create Common Namespace JWT Role
#
# Existing policy:
#   shared-policy
#
# Allowed Kubernetes namespaces:
#   dwlprd1
#
# Service account:
#   vault-auth
############################################################

resource "vault_jwt_auth_backend_role" "common" {
  provider = vault.tfe_sysadmin
  for_each = local.vault_common_jwt_namespaces

  namespace = format(
    "%s/%s",
    var.tfe_hcv_sysadmin_root_namespace,
    each.value.namespace
  )

  backend = vault_jwt_auth_backend.common[
    each.key
  ].path

  role_name = each.value.jwt_role_name
  role_type = "jwt"

  ##########################################################
  # Identity claim
  ##########################################################

  user_claim = "sub"

  user_claim_json_pointer = false

  ##########################################################
  # Token audience
  ##########################################################

  bound_audiences = each.value.jwt_audiences

  ##########################################################
  # Kubernetes restrictions
  ##########################################################

  bound_claims_type         = "glob"

  /*
    Vault's Terraform schema represents bound_claims as a
    string map. Multiple accepted namespace values are passed
    as a comma-separated claim value.
  */

  bound_claims = {
    "/kubernetes.io/namespace" = "*"

    "/kubernetes.io/serviceaccount/name" = (
      each.value.kubernetes_service_account
    )
  }

  ##########################################################
  # Attach the existing policy
  ##########################################################

  token_policies = [
    each.value.existing_policy_name
  ]

  token_ttl = (
    each.value.default_lease_ttl_seconds
  )

  token_max_ttl = (
    each.value.max_lease_ttl_seconds
  )

  token_type = "service"

  lifecycle {
    precondition {
      condition = (
        each.value.existing_policy_name != null &&
        trimspace(each.value.existing_policy_name) != ""
      )

      error_message = "The common Vault JWT role requires an existing common namespace policy."
    }

    precondition {
      condition = (
        length(
          each.value.allowed_kubernetes_namespaces
        ) > 0
      )

      error_message = "The common Vault JWT role requires at least one allowed Kubernetes namespace."
    }
  }
}
 
