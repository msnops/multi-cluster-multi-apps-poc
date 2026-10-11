# --------------------------------------------------------------------------- Vault
def vault_login() -> hvac.Client:
    client = hvac.Client(
        url=env("VAULT_ADDR", required=True),
        namespace=env("VAULT_NAMESPACE") or None,
        verify=env("VAULT_CACERT") or True,
        timeout=30,
    )
    jwt_path = env("VAULT_K8S_JWT_PATH", "/var/run/secrets/kubernetes.io/serviceaccount/token")
    try:
        with open(jwt_path, encoding="utf-8") as fh:
            jwt = fh.read().strip()
    except OSError as exc:
        raise Fatal(f"Cannot read service account token at {jwt_path}: {exc.strerror}") from None
    client.auth.kubernetes.login(
        role=env("VAULT_ROLE", required=True), jwt=jwt, mount_point=env("VAULT_K8S_MOUNT", "kubernetes")
    )
    if not client.is_authenticated():
        raise Fatal("Vault login did not produce an authenticated client")
    LOG.info("Authenticated to Vault with role %s", env("VAULT_ROLE"))
    return client


def read_state(client: hvac.Client, mount: str, path: str) -> tuple[int, dict]:
    """Return (current_version, custom_metadata). Uses metadata only, so the writer never needs read access to data."""
    try:
        md = client.secrets.kv.v2.read_secret_metadata(path=path, mount_point=mount)["data"]
    except hvac.exceptions.InvalidPath:
        return 0, {}
    current = int(md.get("current_version", 0))
    version_info = (md.get("versions") or {}).get(str(current), {})
    if version_info.get("destroyed") or version_info.get("deletion_time"):
        return current, {}  # current version was deleted: treat as missing
    return current, md.get("custom_metadata") or {}
