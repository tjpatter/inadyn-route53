"""
inadyn-compatible Dynamic DNS handler for AWS Lambda.

Implements the DynDNS v2 update protocol used by inadyn clients (including
UniFi/UCG-Fiber gateways) to update Route53 A records via a Lambda Function URL.

Protocol:
  GET /nic/update?hostname=<fqdn>&myip=<ipv4>
  Authorization: Basic <base64(username:password)>

Response codes (plain text body):
  good <ip>  - Record updated successfully
  nochg <ip> - IP unchanged, no update performed
  nohost     - Hostname not configured in this function
  badauth    - Invalid credentials
  notfqdn    - Missing or malformed hostname parameter
  911        - Server-side error

Environment variables (set by CloudFormation):
  ROUTE53_ZONE_ID  - Route53 Hosted Zone ID
  DDNS_HOSTNAME    - Fully qualified domain name this function manages
  DNS_TTL          - DNS record TTL in seconds
  SECRET_NAME      - Secrets Manager secret name or ARN
"""

import base64
import json
import logging
import os
import re
import time
from typing import Optional, Tuple

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# ---------------------------------------------------------------------------
# Credential caching
# Credentials are cached in Lambda memory to reduce Secrets Manager API
# calls. The cache expires after CREDENTIAL_CACHE_TTL seconds.
# ---------------------------------------------------------------------------
_cached_credentials: Optional[Tuple[str, str]] = None
_credential_cache_expires: float = 0.0
CREDENTIAL_CACHE_TTL = 300  # 5 minutes


def get_credentials() -> Tuple[str, str]:
    """
    Retrieve DDNS credentials from Secrets Manager.

    Results are cached in Lambda memory for CREDENTIAL_CACHE_TTL seconds to
    reduce Secrets Manager API calls and latency on subsequent requests.

    Returns:
        Tuple of (username, password).

    Raises:
        Exception: If the secret cannot be retrieved or is malformed.
    """
    global _cached_credentials, _credential_cache_expires

    now = time.monotonic()
    if _cached_credentials is not None and now < _credential_cache_expires:
        return _cached_credentials

    secret_name = os.environ["SECRET_NAME"]
    client = boto3.client("secretsmanager")
    response = client.get_secret_value(SecretId=secret_name)
    secret = json.loads(response["SecretString"])

    username = secret["username"]
    password = secret["password"]

    _cached_credentials = (username, password)
    _credential_cache_expires = now + CREDENTIAL_CACHE_TTL

    logger.info("Credentials refreshed from Secrets Manager")
    return _cached_credentials


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_basic_auth(headers: dict) -> Optional[Tuple[str, str]]:
    """
    Parse an HTTP Basic Auth header.

    Args:
        headers: HTTP headers dict. Header names are lowercased by Lambda
                 Function URL, but we check both cases for safety.

    Returns:
        Tuple of (username, password), or None if the header is absent or
        cannot be decoded.
    """
    auth_header = headers.get("authorization") or headers.get("Authorization", "")
    if not auth_header.startswith("Basic "):
        return None

    try:
        decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
        username, password = decoded.split(":", 1)
        return username, password
    except Exception:
        return None


def is_valid_ipv4(ip: str) -> bool:
    """Return True if *ip* is a syntactically valid IPv4 address."""
    pattern = r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$"
    match = re.match(pattern, ip)
    if not match:
        return False
    return all(0 <= int(octet) <= 255 for octet in match.groups())


def get_current_route53_ip(zone_id: str, hostname: str) -> Optional[str]:
    """
    Return the current A record value for *hostname* in Route53, or None.

    Args:
        zone_id:  Route53 Hosted Zone ID.
        hostname: Fully qualified domain name (trailing dot optional).

    Returns:
        IPv4 address string if a record exists, otherwise None.
    """
    client = boto3.client("route53")
    # Route53 stores and returns names with a trailing dot.
    normalized = hostname.rstrip(".") + "."

    try:
        response = client.list_resource_record_sets(
            HostedZoneId=zone_id,
            StartRecordName=hostname,
            StartRecordType="A",
            MaxItems="1",
        )
        for rrs in response.get("ResourceRecordSets", []):
            if rrs["Name"] == normalized and rrs["Type"] == "A":
                records = rrs.get("ResourceRecords", [])
                if records:
                    return records[0]["Value"]
    except Exception as exc:
        logger.error("Error querying Route53: %s", exc)

    return None


def upsert_route53_record(
    zone_id: str, hostname: str, ip: str, ttl: int
) -> None:
    """
    Create or update an A record in Route53.

    Args:
        zone_id:  Route53 Hosted Zone ID.
        hostname: Fully qualified domain name.
        ip:       IPv4 address to set.
        ttl:      DNS TTL in seconds.

    Raises:
        Exception: If the Route53 API call fails.
    """
    client = boto3.client("route53")
    client.change_resource_record_sets(
        HostedZoneId=zone_id,
        ChangeBatch={
            "Comment": f"inadyn-route53: {hostname} -> {ip}",
            "Changes": [
                {
                    "Action": "UPSERT",
                    "ResourceRecordSet": {
                        "Name": hostname,
                        "Type": "A",
                        "TTL": ttl,
                        "ResourceRecords": [{"Value": ip}],
                    },
                }
            ],
        },
    )


def make_response(status_code: int, body: str) -> dict:
    """Build a Lambda Function URL / API Gateway proxy response."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "text/plain"},
        "body": body,
    }


# ---------------------------------------------------------------------------
# Lambda handler
# ---------------------------------------------------------------------------

def lambda_handler(event: dict, context) -> dict:
    """
    Main Lambda entry point implementing the DynDNS v2 update protocol.

    Expects a GET request to /nic/update with query parameters:
      hostname - the FQDN to update
      myip     - the new IPv4 address (falls back to the client's source IP)

    Authentication is via HTTP Basic Auth checked against credentials stored
    in AWS Secrets Manager.
    """
    # ── Extract request metadata ──────────────────────────────────────────────
    http = event.get("requestContext", {}).get("http", {})
    source_ip = http.get("sourceIp", "unknown")
    method = http.get("method", event.get("httpMethod", "GET"))
    path = http.get("path", event.get("rawPath", "/"))

    logger.info(
        "Request received | method=%s path=%s source_ip=%s",
        method,
        path,
        source_ip,
    )

    # ── Route validation ──────────────────────────────────────────────────────
    if path != "/nic/update":
        logger.warning("Unrecognized path: %s", path)
        return make_response(404, "Not Found")

    if method != "GET":
        return make_response(405, "Method Not Allowed")

    # ── Parse query parameters ────────────────────────────────────────────────
    query_params = event.get("queryStringParameters") or {}
    requested_hostname = (query_params.get("hostname") or "").strip().rstrip(".")
    myip = (query_params.get("myip") or "").strip()

    # ── Validate hostname ─────────────────────────────────────────────────────
    configured_hostname = os.environ["DDNS_HOSTNAME"].strip().rstrip(".")

    if not requested_hostname:
        logger.warning("Missing or empty hostname parameter | source_ip=%s", source_ip)
        return make_response(200, "notfqdn")

    if requested_hostname.lower() != configured_hostname.lower():
        logger.warning(
            "Hostname mismatch | requested=%s configured=%s source_ip=%s",
            requested_hostname,
            configured_hostname,
            source_ip,
        )
        return make_response(200, "nohost")

    # ── Resolve IP address ────────────────────────────────────────────────────
    # Fall back to the client's source IP when myip is not provided.
    if not myip:
        myip = source_ip
        logger.info("No myip parameter; using source IP: %s", myip)

    if not is_valid_ipv4(myip):
        logger.warning(
            "Invalid IP address | myip=%s source_ip=%s", myip, source_ip
        )
        return make_response(200, "911")

    # ── Authenticate ──────────────────────────────────────────────────────────
    headers = event.get("headers") or {}
    auth = parse_basic_auth(headers)

    if auth is None:
        logger.warning(
            "Missing or malformed Authorization header | source_ip=%s", source_ip
        )
        return make_response(401, "badauth")

    request_username, request_password = auth

    try:
        expected_username, expected_password = get_credentials()
    except Exception as exc:
        logger.error("Failed to retrieve credentials from Secrets Manager: %s", exc)
        return make_response(200, "911")

    if request_username != expected_username or request_password != expected_password:
        logger.warning(
            "Authentication failed | username=%s source_ip=%s",
            request_username,
            source_ip,
        )
        return make_response(200, "badauth")

    # ── Check current DNS record ──────────────────────────────────────────────
    zone_id = os.environ["ROUTE53_ZONE_ID"]
    ttl = int(os.environ.get("DNS_TTL", "60"))

    current_ip = get_current_route53_ip(zone_id, configured_hostname)

    if current_ip == myip:
        logger.info(
            "IP unchanged | hostname=%s ip=%s", configured_hostname, myip
        )
        return make_response(200, f"nochg {myip}")

    # ── Update Route53 ────────────────────────────────────────────────────────
    logger.info(
        "Updating DNS record | hostname=%s old_ip=%s new_ip=%s ttl=%s",
        configured_hostname,
        current_ip or "<none>",
        myip,
        ttl,
    )

    try:
        upsert_route53_record(zone_id, configured_hostname, myip, ttl)
    except Exception as exc:
        logger.error(
            "Route53 update failed | hostname=%s error=%s", configured_hostname, exc
        )
        return make_response(200, "911")

    logger.info(
        "DNS record updated successfully | hostname=%s ip=%s ttl=%s",
        configured_hostname,
        myip,
        ttl,
    )
    return make_response(200, f"good {myip}")
