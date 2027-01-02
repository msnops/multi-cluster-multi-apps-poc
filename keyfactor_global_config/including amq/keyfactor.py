#!/usr/bin/python3
import base64
import requests
import json
import secrets
import string
from datetime import datetime, timezone
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization.pkcs12 import (
    load_key_and_certificates
)
from optparse import OptionParser
import os
import hvac
from cryptography import x509
from cryptography.x509.oid import NameOID
import ipaddress
import re
from cryptography.hazmat.primitives.asymmetric import rsa

# CONSTANTS

KEYFACTOR_USERNAME = os.environ.get("KEYFACTOR_USERNAME")
KEYFACTOR_PASSWORD = os.environ.get("KEYFACTOR_PASSWORD")
API_SERVER="fis.keyfactorpki.com"
ORGANIZATIONS="FIS"
KEY_ALGORITHM="RSA"
KEY_SIZE="2048"
RED, YELLOW, GREEN, RESET = "\033[1;31m", "\033[1;33m", "\033[1;32m", "\033[0m"
TEMPLATE_COLLECTION_MAPPING = {
    "internal": {
        "pfx_enrollment_template": "WebServer(13Month-ClientandServerAuth)PROD",
        "collection_name": "FIS-PTP DEVOPS_Internal"
    },
    "external": {
        "pfx_enrollment_template": "ExternalSectigo",
        "collection_name": "FIS-PTP DEVOPS_External"
    }
}
DOC = "https://torstonetech.atlassian.net/wiki/spaces/sys/pages/4746969128/PTP+FIS+SSL+KeyFactor"

USAGE = """

    %prog options

    Keyfactor certificate management utility

    Examples:

      %prog --list_collections

      %prog --get_collection_id "FIS-PTP DEVOPS_External Collection"

      %prog --list_certificates

      %prog --list_certificates 4443

      %prog --find_certificate api.msndev5.sp.fisglobal.com

      %prog --list_pfx_templates

      %prog --get_pfx_template_id ExternalSectigo

      %prog --request_pfx

      %prog --renew_pfx_certificate

      %prog --save_to_vault --certificate_requests_in_json '{...}' --renewed_ids_in_json '{...}'

    See """     + DOC

##############################
# Functions
##############################

def read_options(passed_args = None):
    """ Reads the command line and returns options and arguments where
        * options is the settings for the command line flags,
        * args is the list of the (non-flag) arguments
    """
    parser = OptionParser(USAGE)
    parser.set_defaults()

    parser.add_option('--lc', '--list_collections', dest='list_collections',
        action="store_true", default=False,
        help="Lists all the keyfactor collection groups"
    )
    parser.add_option("--gc", "--get_collection_id",
        dest="get_collection_id", metavar="COLLECTION_NAME",
        help="Get collection ID for the given collection name"
    )

    parser.add_option("-l", "--list_certificates",
        action="store_true", dest="list_certificates",
        default=False,
        help="List certificates from all collections"
    )

    parser.add_option("--ci", "--collection_id",
        dest="collection_id", type="int",
        help="Collection ID used with --list_certificates"
    )

    parser.add_option("--fc", "--find_certificate",
        dest="find_certificate", metavar="COMMON_NAME",
        help="Find an active certificate using its common name"
    )

    parser.add_option("--cn", "--check_renewal", dest="check_renewal",
        action="store_true", default=False,
        help="Print requests whose certificate expires within --renewal_days")

    parser.add_option("--rd", "--renewal_days", dest="renewal_days",
        type="int", default=30
    )

    parser.add_option("--of", "--output_file", dest="output_file",
        help="Write JSON result to this file"
    )

    parser.add_option("--pt", "--list_pfx_templates",
        action="store_true", dest="list_pfx_templates",
        default=False,
        help="List available PFX enrollment templates"
    )

    parser.add_option("--gpt", "--get_pfx_template_id",
        dest="get_pfx_template_id", metavar="TEMPLATE_NAME",
        help="Get PFX enrollment template ID by template name"
    )

    parser.add_option("--rp", "--request_pfx",
        action="store_true", dest="request_pfx",
        default=False,
        help="Request PFX certificate from Keyfactor"
    )

    parser.add_option("--re", "--renew_pfx_certificate",
        action="store_true", dest="renew_pfx_certificate",
        default=False,
        help="Renew PFX certificate in Keyfactor (does not write to Vault)"
    )

    parser.add_option("--sv", "--save_to_vault",
        action="store_true", dest="save_to_vault",
        default=False,
        help="Recover renewed certificates from Keyfactor and write them to Vault"
    )

    parser.add_option("--ri", "--renewed_ids_in_json",
        dest="renewed_ids_in_json",
        help="JSON output of --renew_pfx_certificate, used with --save_to_vault"
    )

    parser.add_option("--rt", "--renewal_type", dest="renewal_type",
        action="store_true", default=False,
        help="Get available renewal type for a certificate"
    )

    parser.add_option("--cid", "--certificate_id", dest="certificate_id", metavar="CERTIFICATE_ID",
        type="int",
        help="Certificate ID used with --renewal_type"
    )

    parser.add_option('--cr', '--certificate_requests_in_json',
        dest='certificate_requests_in_json',
        help='Certificate requests in JSON format to send to keyfactor API'
    )

    parser.add_option("--request_csr",
        action="store_true", dest="request_csr",
        default=False,
        help="Request CSR from Keyfactor"
    )

    parser.add_option("--reconcile", action="store_true", dest="reconcile", default=False,
        help="Issue/renew every certificate described by global_config")
    parser.add_option("--cust_file", dest="cust_file", help="global_config cust.yml")
    parser.add_option("--settings_file", dest="settings_file", help="certs.yaml")
    parser.add_option("--only_env", dest="only_env", help="Limit to envs, e.g. dev or sit,prod")
    parser.add_option("--only_customer", dest="only_customer", help="Limit to one customer")
    parser.add_option("--only_region", dest="only_region", help="Limit to a short region, e.g. nv")
    parser.add_option("--plan", action="store_true", dest="plan", default=False,
        help="With --reconcile: report only, change nothing")

    if passed_args is None:
        return parser.parse_args()

    return parser.parse_args(passed_args)



# Authentication function
def get_auth_headers(user, password, basic_token=None):
    if basic_token:
        basic_auth_value = f"Basic {basic_token}"
    else:
        pair = f"{user}:{password}"
        encoded_creds = base64.b64encode(pair.encode("ascii")).decode("ascii")
        basic_auth_value = f"Basic {encoded_creds}"
    return {
        "Authorization": basic_auth_value,
        "Accept": "application/json",
        "x-CertificateFormat": "PEM",
        "Content-Type": "application/json",
        "x-keyfactor-requested-with": "APIClient"
    }
# Get authentication headers
headers = get_auth_headers(KEYFACTOR_USERNAME, KEYFACTOR_PASSWORD)

# List Collections
def list_collections(api_base=None):
    url = f"https://{API_SERVER}/KeyfactorAPI/CertificateCollections"

    response = requests.get(url, headers=headers, timeout=300)
    if response.status_code == 200:
        collections = response.json()
        return collections
    else:
        raise Exception(f"Error: {response.status_code}, {response.text}")

# Get Collection ID's
def get_collection_id_by_name(collection_name=None):
    """
    Fetch the ID of a certificate collection by its name.
    """
    all_collections=list_collections()
    if collection_name:
        for collection in all_collections:
            if collection["Name"] == collection_name:
                return collection["Id"]
        return None
    else:
        return [
            collection["Id"]
            for collection in all_collections
        ]

#List all certificates from Collections. Every certificate in keyfactor is tied to a collection
def list_certificates(collection_id=None):
    if collection_id:
        collection_ids = [collection_id]
    else:
        collection_ids = get_collection_id_by_name()
    print(collection_ids)

    certificates = []
    for cid in collection_ids:
        print(f"Getting certificates for collection ID: {cid}")
        url = f"https://{API_SERVER}/KeyfactorAPI/Certificates?CollectionId={cid}&ReturnLimit=1000"
        resp = requests.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        certificates.extend(data)
    return certificates

def find_certificate(certificates, common_name):
    common_name = common_name.lower()

    for cert in certificates:
        issued_cn = cert.get("IssuedCN", "").lower()

        if (
            issued_cn == common_name
            and cert.get("CertState") == 1
        ):
            return cert

    return None

# Get all PFX Enrollment templates and their ID's. using these template we can request PFX certificates
def get_pfx_enrollment_templates():
    url = f"https://{API_SERVER}/KeyfactorAPI/Enrollment/CSR/Context/My"
    pfx_templates = []
    resp = requests.get(url, headers=headers)
    resp.raise_for_status()
    data = resp.json()
    pfx_templates.extend(data["Templates"])
    return pfx_templates

def get_pfx_enrollment_template_id_by_name(pfx_enrollment_template_name=None):
    pfx_templates = get_pfx_enrollment_templates()
    for template in pfx_templates:
        if template["Name"] == pfx_enrollment_template_name:
            return template["Id"]
    return None

def generate_password(length=32):

    if length < 15:
        raise ValueError("Password length must be at least 15")
    lowercase = string.ascii_lowercase
    uppercase = string.ascii_uppercase
    digits    = string.digits
    special   = "!@#$%^&*"

    alphanumeric = lowercase + uppercase + digits
    all_characters = alphanumeric + special

    # First character - no special character
    first = secrets.choice(alphanumeric)

    # Middle characters - guarantee required character types
    middle = [
        secrets.choice(lowercase),
        secrets.choice(uppercase),
        secrets.choice(digits),
        secrets.choice(special)
    ]

    # Fill remaining middle characters
    middle += [
        secrets.choice(all_characters)
        for _ in range(length - 6)
    ]

    # Shuffle middle only
    secrets.SystemRandom().shuffle(middle)

    # Last character - no special character
    last = secrets.choice(alphanumeric)

    return first + ''.join(middle) + last

def generate_cert_req_json(request_json=None):
    if request_json is None:
        raise ValueError("Certificate request JSON is required")

    result = {}
    for request_name, cert in request_json.items():
        collection_name = TEMPLATE_COLLECTION_MAPPING[cert["certificate_type"]]["collection_name"]
        collection_id = get_collection_id_by_name(collection_name)
        csr_material = generate_private_key_and_csr(cert)

        payload = {
            "CertificateAuthority": cert["certificate_authority"],
            "Template": cert["keyfactor_pfx_enrollment_template_name"],
            "OwnerRoleName": cert["keyfactor_collection_name"],
            "CSR": csr_material["csr_pem"],
            "IncludeChain": cert.get("include_chain", True),
            "Metadata": {
                "Email-Contact": cert["email"],
                "Device-Type": cert["device_type"],
                "Contact": cert["Contact"],
                "Permissions": cert["Permissions"]
            },
            "SANs": {"dns": cert.get("sans", [])},
            "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        }

        result[request_name] = {
            "payload": payload,
            "collection_id": collection_id,
            "private_key_pem": csr_material["private_key_pem"],
            "csr_pem": csr_material["csr_pem"],
            "common_name": cert["common_name"],
            "vault": {
                "namespace": cert["vault_tls_namespace"],
                "mount": cert["vault_mount"],
                "secret_path": cert["vault_secret_path"],
                "cert_body_key": cert["cert_body_key"],
                "cert_chain_key": cert["cert_chain_key"],
                "private_key_key": cert["private_key_key"],
                "csr_key": cert.get("csr_key", "csr"),
                "pfx_password": None
            }
        }

    return result

def get_cn_from_subject(subject):
    for item in subject.split(","):
        item = item.strip()

        if item.startswith("CN="):
            return item[3:]

    return None


def recover_pfx_certificate(certificate_id, collection_id, pfx_password, common_name=None):
    url = f"https://{API_SERVER}/KeyfactorAPI/Certificates/Recover?collectionId={collection_id}"
    headers.update({
        "Accept": "text/plain",
        "Content-Type": "application/json-patch+json",
        "x-keyfactor-api-version": "1.0",
        "x-keyfactor-requested-with": "APIClient",
        "x-certificateformat": "PFX",
    })

    payload = {
        "Password": pfx_password,
        "UseLegacyEncryption": True,
        "CertID": certificate_id,
        "IncludeChain": True,
        "IncludeSubjectHeader": True,
    }

    if common_name:
        payload["FriendlyName"] = common_name

    print(
        f"Recovering PFX from Keyfactor: "
        f"certificate_id={certificate_id}"
    )

    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=300,
    )

    if response.status_code != 200:

        raise RuntimeError(
            f"Failed to recover certificate from Keyfactor. "
            f"Certificate ID={certificate_id}, "
            f"HTTP={response.status_code}, "
            f"Response={response.text[:1000]}"
        )

    try:

        response_json = response.json()

    except ValueError as exc:

        raise RuntimeError(
            f"Keyfactor recovery returned invalid JSON. "
            f"Certificate ID={certificate_id}"
        ) from exc

    pfx_base64 = response_json.get("PFX")

    if not pfx_base64:

        raise RuntimeError(
            f"Keyfactor recovery succeeded but no PFX "
            f"was returned. Certificate ID={certificate_id}"
        )

    extracted_pfx = extract_pfx_for_vault(
        pfx_base64=pfx_base64,
        pfx_password=pfx_password,
    )

    return extracted_pfx

def legacy_request_pfx_certificate(request_json=None):
    request_json = request_json

    url = f"https://{API_SERVER}/KeyfactorAPI/Enrollment/PFX"

    certificate_requests = generate_cert_req_json(request_json)

    # Get existing certificates only once
    existing_certificates = list_certificates()

    results = {}

    for request_name, request_data in certificate_requests.items():

        payload = request_data["payload"]
        common_name = get_cn_from_subject(payload["Subject"])

        vault_client = vault_login(request_data["vault"]["namespace"])
        vault_mount = request_data["vault"]["mount"]
        vault_path = request_data["vault"]["secret_path"]

        existing_vault_secret = get_vault_certificate(
            client=vault_client,
            mount=vault_mount,
            path=vault_path,
            cert_key=request_data["vault"]["cert_body_key"],
            private_key=request_data["vault"]["private_key_key"],
            chain_key=request_data["vault"]["cert_chain_key"],
        )

        vault_certificate_id = None
        vault_serial_number = None

        if existing_vault_secret:

            print(f"{GREEN}Certificate already exists in Vault: {vault_mount}/{vault_path} {RESET}")

            vault_certificate_id = existing_vault_secret.get("keyfactor_certificate_id")
            vault_serial_number = existing_vault_secret.get("serial_number")
            results[request_name] = {
                "status": "exists_in_vault",
                "vault_path": vault_path,
            }

        else:
            print(f"{YELLOW}Certificate not found in Vault: {vault_mount}/{vault_path} {RESET}")

        existing_cert = find_certificate(
            existing_certificates,
            common_name
        )

        if existing_cert:
            keyfactor_certificate_id = existing_cert["Id"]
            keyfactor_serial_number = existing_cert.get("SerialNumber")

            certificate_matches = bool(existing_vault_secret) and (
                (
                    vault_certificate_id is not None
                    and str(vault_certificate_id) == str(keyfactor_certificate_id)
                )
                or (
                    vault_serial_number
                    and keyfactor_serial_number
                    and str(vault_serial_number).lower() == str(keyfactor_serial_number).lower()
                )
            )

            if certificate_matches:
                print(f"{GREEN}Vault certificate matches Keyfactor: {common_name}{RESET}")

                results[request_name] = {
                    "status": "exists_in_vault",
                    "vault_path": vault_path,
                    "keyfactor_certificate_id": keyfactor_certificate_id,
                    "serial_number": keyfactor_serial_number,
                }

                continue
            if existing_vault_secret:
                print(f"{YELLOW}Certificate CN exists in Keyfactor but does not match Vault: {common_name}{RESET}")
            else:
                print(f"{YELLOW}Certificate CN exists in Keyfactor but not in Vault, recovering: {common_name}{RESET}")

            pfx_password = generate_password()
            extracted_pfx = recover_pfx_certificate(certificate_id=keyfactor_certificate_id, collection_id=request_data["collection_id"], pfx_password=pfx_password, common_name=common_name)

            print(f"{GREEN} Certificate successfully recovered from Keyfactor {RESET}")


        else:
            print(f"{YELLOW} Certificate not found in Keyfactor: {common_name} {RESET}")
            print(payload)
            pfx_password = generate_password()
            payload["Password"] = pfx_password

            response = requests.post(url, headers=headers, timeout=300, json=payload)
            if response.status_code != 200:
                try:
                    error_body = json.dumps(response.json(), indent=2)
                except ValueError:
                    error_body = response.text

                print(f"{RED}Keyfactor error response:\n{error_body}{RESET}", flush=True)

                raise RuntimeError(
                    f"{RED}Keyfactor PFX enrollment failed for "
                    f"{request_name}. "
                    f"HTTP={response.status_code}, "
                    f"Response={error_body}{RESET}"
                )

            response_json = response.json()

            keyfactor_certificate_id = response_json.get("KeyfactorId")

            extracted_pfx = recover_pfx_certificate(certificate_id=keyfactor_certificate_id, collection_id=request_data["collection_id"], pfx_password=pfx_password, common_name=common_name)

            print(f"{GREEN} New certificate successfully enrolled in Keyfactor {RESET}")

        # =====================================================
        # Store recovered OR newly enrolled certificate in Vault
        # =====================================================

        certificate_metadata = get_certificate_metadata(extracted_pfx["tls.crt"])
        save_certificate_to_vault(
            client=vault_client,
            request_data=request_data,
            certificate=extracted_pfx["tls.crt"],
            private_key=extracted_pfx["tls.key"],
            certificate_chain=extracted_pfx["ca.crt"],
            password=pfx_password,
            certificate_metadata=certificate_metadata,
            keyfactor_certificate_id=keyfactor_certificate_id
        )

        print(f"{GREEN} Certificate successfully written to Vault: {vault_mount}/{vault_path} {RESET}")

        results[request_name] = {
            "status": (
                "recovered_from_keyfactor"
                if existing_cert
                else "newly_enrolled"
            ),
            "certificate_id": (
                keyfactor_certificate_id
                if existing_cert
                else
                    response_json.get("KeyfactorId")
            ),
            "vault_path": vault_path,
        }

    return results

def certificate_needs_renewal(expiry, renewal_days=30):
    if not expiry:
        raise ValueError(
            "Certificate expiry is missing from Vault"
        )

    expiry_date = datetime.fromisoformat(
        expiry.replace("Z", "+00:00")
    )

    now = datetime.now(timezone.utc)

    remaining = expiry_date - now

    days_remaining = remaining.total_seconds() / 86400

    needs_renewal = (days_remaining <= renewal_days)

    return needs_renewal, days_remaining

def check_renewal(request_json, renewal_days=30):
    to_renew = {}
    for name, cert in request_json.items():
        client = vault_login(cert["vault_tls_namespace"])
        secret = get_vault_certificate(
            client=client, mount=cert["vault_mount"],
            path=cert["vault_secret_path"],
            cert_key=cert["cert_body_key"],
            private_key=cert["private_key_key"],
            chain_key=cert["cert_chain_key"])
        if not secret:
            print(f"{YELLOW}{name}: not found in Vault, skipping{RESET}")
            continue
        meta = get_certificate_metadata(secret[cert["cert_body_key"]])
        needs, days = certificate_needs_renewal(meta["expiry"], renewal_days)
        print(f"{name}: expires={meta['expiry']}, days_remaining={days:.1f}")
        if needs:
            to_renew[name] = cert
    return to_renew

def renew_pfx_certificate(request_json, renewal_days=30):
    """Renew in Keyfactor only. Vault is written later by save_renewed_to_vault()."""

    certificate_requests = generate_cert_req_json(request_json)

    results = {}

    for request_name, request_data in certificate_requests.items():
        url = f"https://{API_SERVER}/KeyfactorAPI/Enrollment/Renew?CollectionId={request_data['collection_id']}"

        payload = request_data["payload"]
        common_name = request_data["common_name"]

        vault = request_data["vault"]
        vault_client = vault_login(vault["namespace"])
        vault_mount = vault["mount"]
        vault_path = vault["secret_path"]

        # ---------------------------------------------
        # Get existing certificate from Vault
        # ---------------------------------------------

        vault_secret = get_vault_certificate(
            client=vault_client,
            mount=vault_mount,
            path=vault_path,
            cert_key=vault["cert_body_key"],
            private_key=vault["private_key_key"],
            chain_key=vault["cert_chain_key"],
        )

        if not vault_secret:

            print(f"{RED} Certificate missing/incomplete in Vault: {vault_mount}/{vault_path} {RESET}")

            results[request_name] = {
                "status": "not_found_in_vault",
            }
            raise RuntimeError(
                f"{RED}Certificate missing or incomplete in Vault for "
                f"{request_name}: {vault_mount}/{vault_path}. "
                f"Check the path and the keys {vault['cert_body_key']}, "
                f"{vault['private_key_key']}, {vault['cert_chain_key']}{RESET}"
            )

            # continue is unreachable because of the raise above

        # ---------------------------------------------
        # Read the actual certificate
        # ---------------------------------------------

        certificate_pem = vault_secret[vault["cert_body_key"]]
        certificate_metadata = get_certificate_metadata(certificate_pem)
        expiry = certificate_metadata["expiry"]
        thumbprint = certificate_metadata["thumbprint"]

        # ---------------------------------------------
        # Check expiry
        # ---------------------------------------------

        needs_renewal, days_remaining = certificate_needs_renewal(expiry, renewal_days=renewal_days)

        print(f"{request_name}: expires={expiry}, days_remaining={days_remaining:.1f}")

        if not needs_renewal:

            print(f"{GREEN} Certificate does not require renewal {RESET}")

            results[request_name] = {
                "status": "renewal_not_required",
                "expiry": expiry,
                "days_remaining": round(days_remaining, 1)
            }

            continue

        # ---------------------------------------------
        # Renewal required
        # ---------------------------------------------

        certificate_id = vault_secret.get("keyfactor_certificate_id")

        if not certificate_id:

            raise RuntimeError(
                f"{RED} Certificate requires renewal but "
                f"keyfactor_certificate_id is missing "
                f"from Vault: "
                f"{vault_mount}/{vault_path} {RESET}"
            )

        print(f"{YELLOW} Certificate requires renewal: {request_name}, Keyfactor ID={certificate_id} {RESET}")

        payload["CertificateId"] = certificate_id
        payload["Thumbprint"] = thumbprint

        # Keyfactor only allows renewing certificates that are available to renew
        renewal_available_status = get_available_renewal_type(certificate_id=certificate_id, collection_id=request_data["collection_id"])

        if renewal_available_status["status"] == "permission_denied":
            print(f"{RED}Skipping {request_name}: Status: {renewal_available_status['status']} {RESET}")
            results[request_name] = {"status": "permission_denied"}
            continue

        print(f"Trying to renew the certificate with id: {certificate_id}")
        response = requests.post(url, headers=headers, timeout=300, json=payload)
        if response.status_code != 200:

            raise RuntimeError(
                f"{RED }Keyfactor PFX renewal failed for "
                f"{request_name}. "
                f"HTTP={response.status_code}, "
                f"Response={response.text[:1000]} {RESET}"
            )
        response_json = response.json()

        new_keyfactor_id = response_json.get("KeyfactorId")

        # The response contains the PFX password - never print it.
        print(
            f"{GREEN} Certificate renewed in Keyfactor: old_id={certificate_id}, "
            f"new_id={new_keyfactor_id}, serial={response_json.get('SerialNumber')}, "
            f"disposition={response_json.get('RequestDisposition')} {RESET}"
        )

        results[request_name] = {
            "status": "renewed",
            "keyfactor_id": new_keyfactor_id,
            "serial_number": response_json.get("SerialNumber"),
            "thumbprint": response_json.get("Thumbprint"),
            "collection_id": request_data["collection_id"],
            "common_name": common_name,
        }

    return results

def save_renewed_to_vault(request_json, renewed_json):
    """Recover renewed certificates by Keyfactor ID and write them to Vault.

    Safe to re-run: it only recovers and overwrites the Vault secret, it never
    renews again.
    """

    certificate_requests = generate_cert_req_json(request_json)

    results = {}

    for request_name, renewed in renewed_json.items():

        if renewed.get("status") != "renewed":
            continue

        if request_name not in certificate_requests:
            print(f"{YELLOW}{request_name}: not in certificate requests, skipping{RESET}")
            continue

        request_data = certificate_requests[request_name]
        vault = request_data["vault"]
        vault_client = vault_login(vault["namespace"])

        # Recovery password is chosen by us; Harness may supply a fixed one.
        pfx_password = os.environ.get("PFX_PASSWORD") or generate_password()
        keyfactor_certificate_id = renewed["keyfactor_id"]
        common_name = renewed.get("common_name") or request_data["common_name"]

        extracted_pfx = recover_pfx_certificate(
            certificate_id=keyfactor_certificate_id,
            collection_id=request_data["collection_id"],
            pfx_password=pfx_password,
            common_name=common_name,
        )

        certificate_metadata = get_certificate_metadata(extracted_pfx["tls.crt"])

        save_certificate_to_vault(
            client=vault_client,
            request_data=request_data,
            certificate=extracted_pfx["tls.crt"],
            private_key=extracted_pfx["tls.key"],
            certificate_chain=extracted_pfx["ca.crt"],
            password=pfx_password,
            certificate_metadata=certificate_metadata,
            keyfactor_certificate_id=keyfactor_certificate_id,
        )

        print(f"{GREEN} Certificate successfully written to Vault: {vault['mount']}/{vault['secret_path']} {RESET}")

        results[request_name] = {
            "status": "renewed_and_stored_in_vault",
            "certificate_id": keyfactor_certificate_id,
            "common_name": certificate_metadata["common_name"],
            "expiry": certificate_metadata["expiry"],
            "serial_number": certificate_metadata["serial_number"],
            "vault_path": vault["secret_path"],
        }

    return results

def get_available_renewal_type(certificate_id, collection_id):
    url = f"https://{API_SERVER}/KeyfactorAPI/Enrollment/AvailableRenewal/Id/{certificate_id}"

    params = {
        "collectionId": collection_id
    }

    headers.update({
        "accept": "text/plain",
        "x-keyfactor-api-version": "1.0",
        "x-keyfactor-requested-with": "APIClient",
    })

    print(
        f"Checking renewal availability for certificate "
        f"{certificate_id} in collection {collection_id}"
    )

    response = requests.get(
        url,
        headers=headers,
        params=params,
        timeout=30,
    )

    if response.status_code == 403:
        print(
            f"{RED}Permission denied checking renewal availability "
            f"for certificate {certificate_id}: "
            f"{response.text}{RESET}"
        )

        return {
            "available": False,
            "renewal_type": None,
            "status": "permission_denied",
            "certificate_id": certificate_id,
            "collection_id": collection_id,
        }

    response.raise_for_status()

    data = response.json()

    renewal_type = data.get("AvailableRenewalType", 0)

    return {
        "available": renewal_type in (1, 2),
        "renewal_type": renewal_type,
        "status": "available" if renewal_type in (1, 2) else "not_available",
        "certificate_id": certificate_id,
        "collection_id": collection_id,
        "message": data.get("Message", ""),
    }

def get_certificate_metadata(certificate_pem):

    cert = x509.load_pem_x509_certificate(
        certificate_pem.encode("utf-8")
    )

    common_names = cert.subject.get_attributes_for_oid(
        NameOID.COMMON_NAME
    )

    common_name = (
        common_names[0].value
        if common_names
        else None
    )

    try:
        san_extension = cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        )

        sans = san_extension.value.get_values_for_type(
            x509.DNSName
        )

    except x509.ExtensionNotFound:
        sans = []

    return {
        "common_name": common_name,
        "serial_number": format(
            cert.serial_number,
            "X",
        ),
        "not_before": cert.not_valid_before_utc.isoformat(),
        "expiry": cert.not_valid_after_utc.isoformat(),
        "issuer": cert.issuer.rfc4514_string(),
        "subject": cert.subject.rfc4514_string(),
        "sans": sans,
        "thumbprint": cert.fingerprint(hashes.SHA1()).hex().upper(),
    }

def extract_pfx_for_vault(pfx_base64, pfx_password):
    pfx_bytes = base64.b64decode(pfx_base64)
    private_key, certificate, additional_certificates = (
        load_key_and_certificates(
            pfx_bytes,
            pfx_password.encode()
        )
    )

    private_key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption()
    )

    certificate_pem = certificate.public_bytes(
        serialization.Encoding.PEM
    )

    chain_pem = b""

    if additional_certificates:
        chain_pem = b"".join(
            cert.public_bytes(serialization.Encoding.PEM)
            for cert in additional_certificates
        )

    return {
        "tls.crt": certificate_pem.decode(),
        "tls.key": private_key_pem.decode(),
        "ca.crt": chain_pem.decode()
    }

def get_env(name, default=None, required=False):
    value = os.environ.get(name, default)

    if required and not value:
        raise RuntimeError(
            f"Missing required environment variable: {name}"
        )

    return value

def vault_login(namespace, addr=None, role=None, auth_mount=None):
    client = hvac.Client(
        url=addr or get_env("VAULT_ADDR", required=True),
        namespace=namespace or None,
        verify=get_env("VAULT_CACERT") or True,
        timeout=30,
    )

    jwt_path = get_env(
        "VAULT_K8S_JWT_PATH",
        "/var/run/secrets/kubernetes.io/serviceaccount/token",
    )

    try:
        with open(jwt_path, encoding="utf-8") as fh:
            jwt = fh.read().strip()
    except OSError as exc:
        raise RuntimeError(
            f"Cannot read Kubernetes service account token "
            f"from {jwt_path}: {exc}"
        ) from exc

    client.auth.kubernetes.login(
        role=role or get_env("VAULT_ROLE", required=True),
        jwt=jwt,
        mount_point=auth_mount or get_env(
            "VAULT_K8S_MOUNT",
            "kubernetes",
        ),
    )

    if not client.is_authenticated():
        raise RuntimeError(
            "Vault Kubernetes authentication failed"
        )

    return client

def get_vault_certificate(client, mount, path, cert_key, private_key, chain_key,):
    try:
        response = client.secrets.kv.v2.read_secret_version(
            path=path,
            mount_point=mount,
            raise_on_deleted_version=True,
        )

    except hvac.exceptions.InvalidPath:
        return None

    secret = response["data"]["data"]

    required_keys = [
        cert_key,
        private_key,
        chain_key,
    ]

    missing_keys = [
        key
        for key in required_keys
        if not secret.get(key)
    ]

    if missing_keys:
        return None

    return secret

def save_certificate_to_vault(client, request_data, certificate, private_key, certificate_chain, password, certificate_metadata, keyfactor_certificate_id, extra=None):

    vault_data = request_data["vault"]
    secret = {
        vault_data["cert_body_key"]: certificate,
        vault_data["private_key_key"]: private_key,
        vault_data["cert_chain_key"]: certificate_chain,
    }
    if password:
        secret["password"] = password
    if certificate_metadata:
        secret.update({
            "common_name": certificate_metadata["common_name"],
            "serial_number": certificate_metadata["serial_number"],
            "not_before": certificate_metadata["not_before"],
            "expiry": certificate_metadata["expiry"],
            "issuer": certificate_metadata["issuer"],
            "subject": certificate_metadata["subject"],
            "sans": ",".join(certificate_metadata["sans"]),
            "thumbprint": certificate_metadata["thumbprint"],
            "keyfactor_certificate_id": keyfactor_certificate_id,
        })
    secret.update(extra or {})

    response = client.secrets.kv.v2.create_or_update_secret(
        path=vault_data["secret_path"],
        mount_point=vault_data["mount"],
        secret=secret,
    )

    return response

def write_output(options, data):
    if options.output_file:
        with open(options.output_file, "w") as f:
            json.dump(data, f, separators=(",", ":"))

################################################
# Main Function                                #
################################################
def main():
    options, args = read_options()

    if options.reconcile:
        if not options.cust_file or not options.settings_file:
            raise RuntimeError("--cust_file and --settings_file are required with --reconcile")
        results, failed = reconcile(options)
        write_output(options, results)
        if failed:
            raise RuntimeError(f"Failed: {', '.join(failed)}")

    elif options.list_collections:
        collections = list_collections()
        print(json.dumps(collections, indent=4))

    elif options.get_collection_id:

        collection_id = get_collection_id_by_name(
            options.get_collection_id
        )

        if collection_id is None:
            raise RuntimeError(
                f"Collection not found: "
                f"{options.get_collection_id}"
            )

        print(collection_id)

    elif options.list_certificates:

        certificates = list_certificates(collection_id=options.collection_id)

        print(json.dumps(certificates, indent=4))

    elif options.renewal_type:

        if not options.collection_id:
            raise RuntimeError(
                "--collection_id is required with --renewal_type"
            )
        if not options.certificate_id:
            raise RuntimeError(
                "--certificate_id is required with --renewal_type"
            )

        renewal_type = get_available_renewal_type(
            certificate_id=options.certificate_id,
            collection_id=options.collection_id
        )
        print(f"{options.certificate_id}: AvailableRenewalType={renewal_type}")

    elif options.find_certificate:

        certificates = list_certificates(collection_id=options.collection_id)

        certificate = find_certificate(certificates, options.find_certificate)

        if certificate is None:
            raise RuntimeError(
                f"Certificate not found: "
                f"{options.find_certificate}"
            )

        print(json.dumps(certificate, indent=4))

    elif options.list_pfx_templates:

        templates = get_pfx_enrollment_templates()

        print(json.dumps(templates, indent=4))


    elif options.request_pfx:
        if not options.certificate_requests_in_json:
            raise RuntimeError(
                "--certificate_requests_in_json is required with --request_pfx"
            )

        certificate_requests = json.loads(options.certificate_requests_in_json)
        request_pfx_certificate(certificate_requests)

    elif options.request_csr:
        if not options.certificate_requests_in_json:
            raise RuntimeError(
                "--certificate_requests_in_json is required with --request_csr"
            )

        certificate_requests = json.loads(options.certificate_requests_in_json)
        request_csr_certificate(certificate_requests)

    elif options.check_renewal:
        reqs = json.loads(options.certificate_requests_in_json)
        result = check_renewal(reqs, options.renewal_days)
        write_output(options, result)

    elif options.renew_pfx_certificate:
        if not options.certificate_requests_in_json:
            raise RuntimeError(
                "--certificate_requests_in_json is required with --renew_pfx_certificate"
            )
        certificate_requests = json.loads(options.certificate_requests_in_json)
        results = renew_pfx_certificate(
            certificate_requests, renewal_days=options.renewal_days
        )
        write_output(options, results)

    elif options.save_to_vault:
        if not options.certificate_requests_in_json:
            raise RuntimeError(
                "--certificate_requests_in_json is required with --save_to_vault"
            )
        if not options.renewed_ids_in_json:
            raise RuntimeError(
                "--renewed_ids_in_json is required with --save_to_vault"
            )
        certificate_requests = json.loads(options.certificate_requests_in_json)
        renewed = json.loads(options.renewed_ids_in_json)
        results = save_renewed_to_vault(certificate_requests, renewed)
        write_output(options, results)

    else:

        raise RuntimeError(
            "No valid option provided. "
            "Run keyfactor.py --help"
        )

def generate_private_key_and_csr(cert):
    key_size = int(cert.get("key_size", KEY_SIZE))
    if key_size < 2048:
        raise ValueError("RSA key_size must be at least 2048 bits")

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=key_size)
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, cert["common_name"]),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, cert["organization"]),
        x509.NameAttribute(NameOID.LOCALITY_NAME, cert["city"]),
        x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, cert["state"]),
        x509.NameAttribute(NameOID.COUNTRY_NAME, cert["country"]),
    ])

    builder = x509.CertificateSigningRequestBuilder().subject_name(subject)
    san_names = []
    for san in cert.get("sans", []) or []:
        san = str(san).strip()
        if not san:
            continue
        try:
            san_names.append(x509.IPAddress(ipaddress.ip_address(san)))
        except ValueError:
            san_names.append(x509.DNSName(san))

    if san_names:
        builder = builder.add_extension(x509.SubjectAlternativeName(san_names), critical=False)

    csr = builder.sign(private_key, hashes.SHA256())
    return {
        "private_key_pem": private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8"),
        "csr_pem": csr.public_bytes(serialization.Encoding.PEM).decode("utf-8"),
    }

def get_certificate_pem_by_id(certificate_id, collection_id=None):
    url = f"https://{API_SERVER}/KeyfactorAPI/Certificates/{certificate_id}/Contents"
    params = {"IncludeChain": "true", "Format": "PEM"}
    if collection_id is not None:
        params["CollectionId"] = collection_id

    response = requests.get(url, headers=headers, params=params, timeout=300)
    response.raise_for_status()
    pem = response.text.strip()
    if "-----BEGIN CERTIFICATE-----" not in pem:
        raise RuntimeError(f"Keyfactor returned no PEM certificate for certificate ID {certificate_id}")

    parts = pem.split("-----END CERTIFICATE-----")
    leaf = parts[0].strip() + "\n-----END CERTIFICATE-----\n"
    chain = ""
    if len(parts) > 1:
        remainder = "-----END CERTIFICATE-----".join(parts[1:]).strip()
        if "-----BEGIN CERTIFICATE-----" in remainder:
            chain = remainder + "\n"
    return leaf, chain


def extract_certificate_from_csr_response(response_json, certificate_id=None):
    if isinstance(response_json, dict):
        for key in ("Certificate", "PEM", "CertificatePem", "CertificatePEM", "tls.crt"):
            value = response_json.get(key)
            if isinstance(value, str) and "-----BEGIN CERTIFICATE-----" in value:
                chain = None
                for chain_key in ("CertificateChain", "Chain", "ca.crt"):
                    chain_value = response_json.get(chain_key)
                    if isinstance(chain_value, str):
                        chain = chain_value
                        break
                return value.strip() + "\n", (chain or "").strip() + ("\n" if chain else "")

    if certificate_id:
        return get_certificate_pem_by_id(certificate_id)
    return None, None


def request_csr_certificate(request_json=None):
    if request_json is None:
        raise ValueError("Certificate request JSON is required")

    certificate_requests = generate_cert_req_json(request_json)
    existing_certificates = list_certificates()
    results = {}

    url = f"https://{API_SERVER}/KeyfactorAPI/Enrollment/CSR"

    for request_name, request_data in certificate_requests.items():
        payload = request_data["payload"]
        common_name = request_data["common_name"]
        vault = request_data["vault"]

        vault_client = vault_login(vault["namespace"])
        existing_vault_secret = get_vault_certificate(
            client=vault_client,
            mount=vault["mount"],
            path=vault["secret_path"],
            cert_key=vault["cert_body_key"],
            private_key=vault["private_key_key"],
            chain_key=vault["cert_chain_key"],
        )

        existing_cert = find_certificate(existing_certificates, common_name)
        if existing_vault_secret:
            vault_certificate_id = existing_vault_secret.get("keyfactor_certificate_id")
            vault_serial_number = existing_vault_secret.get("serial_number")
            matches = existing_cert and (
                (vault_certificate_id is not None and str(vault_certificate_id) == str(existing_cert["Id"]))
                or (
                    vault_serial_number
                    and existing_cert.get("SerialNumber")
                    and str(vault_serial_number).lower() == str(existing_cert["SerialNumber"]).lower()
                )
            )
            if matches:
                results[request_name] = {
                    "status": "exists_in_vault",
                    "vault_path": vault["secret_path"],
                    "keyfactor_certificate_id": existing_cert["Id"],
                }
                continue

        upload_csr_material_to_vault(vault_client, request_data)

        response = requests.post(url, headers=headers, timeout=300, json=payload)
        if response.status_code not in (200, 201):
            try:
                error_body = json.dumps(response.json(), indent=2)
            except ValueError:
                error_body = response.text
            raise RuntimeError(
                f"Keyfactor CSR enrollment failed for {request_name}. "
                f"HTTP={response.status_code}, Response={error_body}"
            )

        try:
            response_json = response.json()
        except ValueError:
            response_json = {}

        certificate_id = (
            response_json.get("KeyfactorId")
            or response_json.get("Id")
            or response_json.get("CertificateId")
        )
        certificate_pem, chain_pem = extract_certificate_from_csr_response(
            response_json,
            certificate_id=certificate_id,
        )
        if not certificate_pem:
            raise RuntimeError(
                f"Keyfactor CSR enrollment succeeded but no certificate PEM was returned for {request_name}"
            )

        metadata = get_certificate_metadata(certificate_pem)
        save_certificate_to_vault(
            client=vault_client,
            request_data=request_data,
            certificate=certificate_pem,
            private_key=request_data["private_key_pem"],
            certificate_chain=chain_pem,
            password=None,
            certificate_metadata=metadata,
            keyfactor_certificate_id=certificate_id,
        )

        results[request_name] = {
            "status": "newly_enrolled",
            "certificate_id": certificate_id,
            "vault_path": vault["secret_path"],
        }

    return results


def request_pfx_certificate(request_json=None):
    return request_csr_certificate(request_json)

def upload_csr_material_to_vault(client, request_data):
    """Upload the local private key and CSR before submitting the CSR to Keyfactor."""
    vault = request_data["vault"]

    secret = {}
    try:
        response = client.secrets.kv.v2.read_secret_version(
            path=vault["secret_path"],
            mount_point=vault["mount"],
            raise_on_deleted_version=True,
        )
        secret = response.get("data", {}).get("data", {}).copy()
    except hvac.exceptions.InvalidPath:
        secret = {}

    secret[vault["private_key_key"]] = request_data["private_key_pem"]
    secret[vault["csr_key"]] = request_data["csr_pem"]

    client.secrets.kv.v2.create_or_update_secret(
        path=vault["secret_path"],
        mount_point=vault["mount"],
        secret=secret,
    )

##############################
# global_config reconcile
##############################

ACM_TAG_KEY = "cert-automation"


def by_env(value, env, code=""):
    """A setting is either one value, or a map by env (sit) or env+code (sit2)."""
    if isinstance(value, dict):
        return value.get(f"{env}{code}", value.get(env))
    return value


def certificate_type_for(source, settings, env, code=""):
    value = by_env(source.get("certificate_type"), env, code) or settings["certificate_type"]
    if value not in TEMPLATE_COLLECTION_MAPPING:
        raise ValueError(f"certificate_type must be internal or external, not {value!r} ({env}{code})")
    return value


def flag_for(name, source, settings, env, code=""):
    """cust.yml wins over certs.yaml. Must be a real true/false."""
    value = by_env(source.get(name), env, code)
    if value is None:
        value = by_env(settings.get(name), env, code)
    if value not in (None, True, False):
        raise ValueError(f"{name} must be true or false, not {value!r} ({env}{code})")
    return bool(value)


def build_request(settings, source, env, code, common_name, sans, vault_path, aws_region):
    """One certificate request, in the same shape as --certificate_requests_in_json."""
    cert_type = certificate_type_for(source, settings, env, code)
    kf = settings["keyfactor"]["types"][cert_type]
    store = dict(settings["stores"][env])
    if by_env(source.get("vault_namespace"), env, code):
        store["namespace"] = by_env(source["vault_namespace"], env, code)
    account = by_env(source.get("aws_account"), env, code) or settings.get("aws_accounts", {}).get(env)
    upload = flag_for("upload_to_acm", source, settings, env, code)
    if upload and not aws_region:
        raise ValueError(f"upload_to_acm needs an AWS region ({common_name})")
    return {
        **settings["subject"],
        **settings["metadata"],
        "env": env,
        "certificate_type": cert_type,
        "certificate_authority": kf["certificate_authority"],
        "keyfactor_pfx_enrollment_template_name": TEMPLATE_COLLECTION_MAPPING[cert_type]["pfx_enrollment_template"],
        "keyfactor_collection_name": kf["owner_role_name"],
        "enrollment_pattern_id": kf.get("enrollment_pattern_id"),
        "key_size": settings.get("key_size", 2048),
        "common_name": common_name,
        "sans": list(dict.fromkeys([common_name, *sans])),
        "include_chain": True,
        "store": store,
        "vault_tls_namespace": store["namespace"],
        "vault_mount": settings["vault_mount"],
        "vault_secret_path": vault_path,
        "cert_body_key": "tls.crt",
        "cert_chain_key": "ca.crt",
        "private_key_key": "tls.key",
        "csr_key": "tls.csr",
        "acm_region": aws_region if upload else None,
        "acm_role_arn": (settings.get("acm_role_arn") or {}).get(account),
        "keystore": bool(source.get("keystore", False)),
    }


def regions_of(c):
    """'regions' in cust.yml for several regions, otherwise the customer's default region."""
    if not c.get("regions"):
        return {c.get("default_short_region", ""): c}
    return {short: {**c, "default_region": None, **(r or {}),
                    "default_region": (r or {}).get("aws_region")}
            for short, r in c["regions"].items()}


def load_global_config(cust_file, settings_file, only_env=None, only_customer=None, only_region=None):
    """One request per EKS namespace (cust_summary x region x env code), plus one per
    entry in shared_certs (AMQ, MSK, FTPS and anything else)."""
    import yaml

    with open(cust_file, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    with open(settings_file, encoding="utf-8") as fh:
        settings = yaml.safe_load(fh)
    customers = data.get("cust_summary")
    if not customers:
        raise ValueError(f"No cust_summary in {cust_file}")
    envs = set(only_env.split(",")) if only_env else set(settings["envs"])
    if not envs <= set(settings["envs"]):
        raise ValueError(f"--only_env must be from {settings['envs']}")

    found = {}
    for customer, base in customers.items():
        if only_customer and customer != only_customer:
            continue
        for region, c in regions_of(base).items():
            if only_region and region != only_region:
                continue
            for env in settings["envs"]:
                if env not in envs:
                    continue
                for code in c.get("env_codes", {}).get(env, []):
                    words = {
                        "customer": customer, "env": env, "code": code, "region": region,
                        "env_label": settings.get("env_label", {}).get(env, env),
                        "platform": c.get("platform", ""),
                        "cluster_number": by_env(c.get("eks_cluster"), env) or 1,
                        "domain": by_env(c.get("domain"), env) or settings["domains"][env],
                    }
                    words["cluster"] = settings["cluster_name"].format(**words)
                    words["namespace"] = settings["namespace_name"].format(**words)
                    words["dns_label"] = settings["dns_label"].format(**words)
                    found[f"{words['cluster']}/{words['namespace']}"] = build_request(
                        settings, c, env, code,
                        c.get("common_name", settings["common_name"]).format(**words),
                        [n.format(**words) for n in c.get("sans", settings.get("sans", []))],
                        settings["vault_secret_path"].format(**words),
                        c.get("default_region"))

    # Anything that is not an EKS namespace. One entry per cluster or server.
    for name, c in (data.get("shared_certs") or {}).items():
        env, region = c.get("env"), c.get("region", "global")
        if env not in settings["envs"] or not c.get("common_name"):
            raise ValueError(f"shared_certs.{name} needs env (one of {settings['envs']}) and common_name")
        if (env not in envs or (only_customer and name != only_customer)
                or (only_region and region != only_region)):
            continue
        words = {"type": c.get("type", "other"), "region": region, "env": env, "name": name}
        # Shared services never follow the global ACM default: each entry has to ask
        source = {"upload_to_acm": False, **c}
        found[name] = build_request(
            settings, source, env, "", c["common_name"], c.get("sans", []),
            c.get("vault_secret_path") or settings["service_secret_path"].format(**words),
            c.get("aws_region"))

    if not found:
        raise ValueError("No certificates matched cust.yml and the filters")
    paths = [(r["vault_tls_namespace"], r["vault_secret_path"]) for r in found.values()]
    if len(paths) != len(set(paths)):
        raise ValueError("Two certificates would use the same Vault path: check vault_secret_path")

    unset = sorted({f"{name}.{key}" for name, req in found.items()
                    for key, value in req.items() if "REPLACE_ME" in str(value)})
    if unset:
        raise ValueError(f"Fill in REPLACE_ME values in {settings_file}: {', '.join(unset[:8])}")
    return found, settings


def read_kv(client, mount, path):
    try:
        return client.secrets.kv.v2.read_secret_version(
            path=path, mount_point=mount, raise_on_deleted_version=True)["data"]["data"]
    except hvac.exceptions.InvalidPath:
        return {}


def reason_to_issue(req, secret, renewal_days):
    crt = secret.get(req["cert_body_key"])
    if not crt or not secret.get(req["private_key_key"]):
        return "missing"
    meta = get_certificate_metadata(crt)
    wanted = {n.lower() for n in req["sans"]}
    # Compare with what was asked for last time: a public CA may add names of its own.
    if secret.get("requested_names"):
        if wanted != set(secret["requested_names"].lower().split(",")):
            return "names changed"
    elif not wanted <= {n.lower() for n in meta["sans"]}:
        return "names changed"
    # Secrets written before this change have no certificate_type
    if secret.get("certificate_type") not in (None, req["certificate_type"]):
        return "certificate type changed"
    if req.get("keystore") and not secret.get("keystore.p12"):
        return "keystore missing"
    if certificate_needs_renewal(meta["expiry"], renewal_days)[0]:
        return "expiring"
    return None


def public_key_of(obj):
    return obj.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def split_chain(pems, private_key_pem):
    """Pick the certificate that belongs to our key, then order its issuers."""
    text = "\n".join(pems)
    blocks = re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text, re.S)
    certs = [x509.load_pem_x509_certificate(b.encode()) for b in blocks]
    ours = public_key_of(serialization.load_pem_private_key(private_key_pem.encode(), None))
    leaf = next((c for c in certs if public_key_of(c) == ours), None)
    if leaf is None:
        return None, ""
    chain, current = [], leaf
    while True:
        parent = next((c for c in certs if c.subject == current.issuer
                       and c != current and c not in chain), None)
        if parent is None:
            break
        chain.append(parent)
        current = parent
    pem = lambda c: c.public_bytes(serialization.Encoding.PEM).decode()
    return pem(leaf), "".join(pem(c) for c in chain)


def certificate_and_chain(pems, private_key_pem, certificate_id, collection_id):
    leaf, chain = split_chain(pems, private_key_pem)
    if certificate_id and not (leaf and chain):
        fetched_leaf, fetched_chain = get_certificate_pem_by_id(certificate_id, collection_id)
        leaf, chain = split_chain(pems + [fetched_leaf, fetched_chain], private_key_pem)
    return leaf, chain


def keystore_entries(req, private_key_pem, leaf, chain):
    """PKCS12 keystore for Java brokers (ActiveMQ / Artemis), stored base64 with its password."""
    from cryptography.hazmat.primitives.serialization.pkcs12 import serialize_key_and_certificates

    password = generate_password()
    issuers = [x509.load_pem_x509_certificate(b.encode()) for b in re.findall(
        r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", chain, re.S)]
    keystore = serialize_key_and_certificates(
        req["common_name"].encode(),
        serialization.load_pem_private_key(private_key_pem.encode(), None),
        x509.load_pem_x509_certificate(leaf.encode()), issuers or None,
        serialization.BestAvailableEncryption(password.encode()))
    return {"keystore.p12": base64.b64encode(keystore).decode(), "keystore_password": password}


def store_issued(client, request_data, req, leaf, chain, certificate_id):
    save_certificate_to_vault(
        client=client, request_data=request_data, certificate=leaf,
        private_key=request_data["private_key_pem"], certificate_chain=chain,
        password=None, certificate_metadata=get_certificate_metadata(leaf),
        keyfactor_certificate_id=certificate_id,
        extra={
            "certificate_type": req["certificate_type"],
            "requested_names": ",".join(req["sans"]),
            req["csr_key"]: request_data["csr_pem"],
            **(keystore_entries(req, request_data["private_key_pem"], leaf, chain)
               if req.get("keystore") else {}),
        })


def write_pending(client, req, path, record):
    client.secrets.kv.v2.create_or_update_secret(
        path=path, mount_point=req["vault_mount"], secret=record)


def collect_issued(client, req, pending, pending_path):
    """Has Keyfactor already issued a certificate for the key we saved?"""
    name = TEMPLATE_COLLECTION_MAPPING[req["certificate_type"]]["collection_name"]
    collection_id = get_collection_id_by_name(name)
    key = pending[req["private_key_key"]]
    for item in list_certificates(collection_id):
        if item.get("IssuedCN", "").lower() != req["common_name"].lower() or item.get("CertState") != 1:
            continue
        leaf, chain = certificate_and_chain([], key, item["Id"], collection_id)
        if not leaf:
            continue
        request_data = {
            "private_key_pem": key, "csr_pem": pending[req["csr_key"]],
            "vault": {"mount": req["vault_mount"], "secret_path": req["vault_secret_path"],
                      "cert_body_key": req["cert_body_key"], "cert_chain_key": req["cert_chain_key"],
                      "private_key_key": req["private_key_key"]},
        }
        store_issued(client, request_data, req, leaf, chain, item["Id"])
        write_pending(client, req, pending_path, {"status": "collected"})
        return {"status": "issued", "certificate_id": item["Id"]}
    return None


def enroll(client, name, req):
    """Key and CSR are made here and saved in Vault first. Only the CSR goes to
    Keyfactor. The live secret changes only once a certificate exists."""
    pending_path = f"{req['vault_secret_path']}-pending"
    pending = read_kv(client, req["vault_mount"], pending_path)
    reuse = (pending.get("status") in ("created", "pending", "denied")
             and pending.get("requested_names") == ",".join(req["sans"])
             and pending.get("certificate_type") == req["certificate_type"])
    if reuse:
        collected = collect_issued(client, req, pending, pending_path)
        if collected:
            return collected
        if pending["status"] == "pending":
            return {"status": "pending_approval", "keyfactor_request_id": pending.get("keyfactor_request_id")}
        if pending["status"] == "denied":
            raise RuntimeError(f"Keyfactor denied this request earlier. Fix it, then delete {pending_path}")

    request_data = generate_cert_req_json({name: req})[name]
    if reuse:  # an earlier attempt failed: send the same CSR again
        request_data["private_key_pem"] = pending[req["private_key_key"]]
        request_data["csr_pem"] = request_data["payload"]["CSR"] = pending[req["csr_key"]]
    record = {
        "status": "created",
        req["private_key_key"]: request_data["private_key_pem"],
        req["csr_key"]: request_data["csr_pem"],
        "certificate_type": req["certificate_type"],
        "requested_names": ",".join(req["sans"]),
    }
    write_pending(client, req, pending_path, record)

    if req.get("enrollment_pattern_id"):
        request_data["payload"]["EnrollmentPatternId"] = int(req["enrollment_pattern_id"])
    response = requests.post(
        f"https://{API_SERVER}/KeyfactorAPI/Enrollment/CSR",
        headers=get_auth_headers(KEYFACTOR_USERNAME, KEYFACTOR_PASSWORD),
        timeout=300, json=request_data["payload"])
    if response.status_code not in (200, 201):
        raise RuntimeError(f"Keyfactor CSR enrollment failed. HTTP={response.status_code}, "
                           f"Response={response.text[:1000]}")

    body = response.json()
    info = body.get("CertificateInformation") or body
    certificate_id = info.get("KeyfactorID") or info.get("KeyfactorId") or info.get("Id")
    disposition = str(info.get("RequestDisposition") or "").upper()
    pems = info.get("Certificates") or [info.get("Certificate") or info.get("PEM") or ""]

    if disposition in ("DENIED", "FAILED"):
        write_pending(client, req, pending_path, {**record, "status": "denied"})
        raise RuntimeError(f"Keyfactor {disposition}: {info.get('DispositionMessage')}")

    leaf, chain = None, ""
    if disposition not in ("PENDING", "EXTERNAL_VALIDATION"):
        leaf, chain = certificate_and_chain(
            pems, request_data["private_key_pem"], certificate_id, request_data["collection_id"])

    if not leaf:
        write_pending(client, req, pending_path, {
            **record, "status": "pending", "keyfactor_request_id": info.get("KeyfactorRequestId")})
        return {"status": "pending_approval", "keyfactor_request_id": info.get("KeyfactorRequestId")}

    store_issued(client, request_data, req, leaf, chain, certificate_id)
    write_pending(client, req, pending_path, {"status": "issued"})
    return {"status": "issued", "certificate_id": certificate_id}


def acm_client(region, role_arn=None):
    """Default boto3 credential chain, which is EKS Pod Identity in the job."""
    import boto3

    if not role_arn:
        return boto3.client("acm", region_name=region)
    creds = boto3.client("sts", region_name=region).assume_role(
        RoleArn=role_arn, RoleSessionName="cert-automation")["Credentials"]
    return boto3.client(
        "acm", region_name=region, aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"], aws_session_token=creds["SessionToken"])


def find_acm_arn(acm, tag, common_name):
    """Our tag first. Otherwise adopt the one imported certificate with this name,
    so load balancers already using it keep the same ARN."""
    same_name = []
    for page in acm.get_paginator("list_certificates").paginate():
        for item in page["CertificateSummaryList"]:
            arn = item["CertificateArn"]
            tags = acm.list_tags_for_certificate(CertificateArn=arn)["Tags"]
            if tag in tags:
                return arn, True
            if (item.get("DomainName", "").lower() == common_name.lower()
                    and item.get("Type", "IMPORTED") == "IMPORTED"
                    and not any(t["Key"] == tag["Key"] for t in tags)):
                same_name.append(arn)
    if len(same_name) > 1:
        raise RuntimeError(f"Several ACM certificates for {common_name}; tag the right one "
                           f"{tag['Key']}={tag['Value']}: {same_name}")
    return (same_name[0] if same_name else None), False


def sync_acm(req, name, secret):
    """Import, or re-import on the same ARN, only when ACM differs from Vault."""
    acm = acm_client(req["acm_region"], req["acm_role_arn"])
    tag = {"Key": ACM_TAG_KEY, "Value": f"{req['env']}/{name}"}
    body = secret[req["cert_body_key"]]
    args = {"Certificate": body.encode(), "PrivateKey": secret[req["private_key_key"]].encode()}
    if secret.get(req["cert_chain_key"]):
        args["CertificateChain"] = secret[req["cert_chain_key"]].encode()

    arn, tagged = find_acm_arn(acm, tag, req["common_name"])
    if not arn:
        return f"imported {acm.import_certificate(Tags=[tag], **args)['CertificateArn']}"

    current = acm.get_certificate(CertificateArn=arn)["Certificate"]
    same = get_certificate_metadata(current)["thumbprint"] == get_certificate_metadata(body)["thumbprint"]
    if not same:
        acm.import_certificate(CertificateArn=arn, **args)
    if not tagged:
        acm.add_tags_to_certificate(CertificateArn=arn, Tags=[tag])
    return f"{'up to date' if same else 're-imported'} {arn}"


def reconcile(options):
    global API_SERVER

    requests_by_name, settings = load_global_config(
        options.cust_file, options.settings_file, options.only_env, options.only_customer,
        options.only_region)
    API_SERVER = settings["keyfactor"].get("api_server", API_SERVER)
    limit = settings.get("max_issue_per_run", 5)

    clients, results, failed, issued = {}, {}, [], 0
    for name, req in requests_by_name.items():
        try:
            store = req["store"]
            key = (store["addr"], store["namespace"])
            if key not in clients:
                clients[key] = vault_login(
                    store["namespace"], addr=store["addr"],
                    role=store.get("role"), auth_mount=store.get("auth_mount"))
            client = clients[key]

            secret = read_kv(client, req["vault_mount"], req["vault_secret_path"])
            reason = reason_to_issue(req, secret, options.renewal_days)
            where = f"{store['namespace']}:{req['vault_mount']}/{req['vault_secret_path']}"

            if options.plan:
                action = f"WOULD ISSUE ({reason})" if reason else "up to date"
                print(f"{name}: {action} type={req['certificate_type']} cn={req['common_name']} {where}")
                results[name] = {"status": "plan", "reason": reason}
                continue

            if reason:
                if issued >= limit:
                    raise RuntimeError(f"not issued ({reason}): max_issue_per_run={limit} reached")
                issued += 1
                results[name] = {"reason": reason, **enroll(client, name, req)}
                print(f"{name}: {results[name]['status']} ({reason}) {where}")
                secret = read_kv(client, req["vault_mount"], req["vault_secret_path"])
            else:
                results[name] = {"status": "up_to_date"}
                print(f"{name}: up to date")

            # Runs every time, so an upload that failed earlier is retried.
            # While a renewal is pending this keeps the current certificate in ACM.
            if req["acm_region"] and secret.get(req["cert_body_key"]):
                print(f"{name}: ACM {sync_acm(req, name, secret)}")

        except Exception as exc:  # keep going, fail the run at the end
            print(f"{RED}{name}: FAILED: {exc}{RESET}", flush=True)
            results[name] = {"status": "failed", "error": str(exc)[:500]}
            failed.append(name)

    return results, failed

if __name__ == "__main__":
    main()
