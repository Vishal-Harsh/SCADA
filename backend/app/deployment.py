"""Offline deployment checks. Reports setting names, never secret values."""
import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


@dataclass(frozen=True)
class Issue:
    setting: str
    message: str


def usable_secret(value, minimum=32):
    return len(value) >= minimum and not value.strip().lower().startswith(("replace-", "change-", "your-"))


def https_url(value):
    try:
        parsed = urlsplit(value)
        return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password and not parsed.fragment
    except ValueError:
        return False


def load_environment_file(path, environment=None):
    result = dict(os.environ if environment is None else environment)
    if path and Path(path).is_file():
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
            if match:
                value = match[2].strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                result[match[1]] = value
    return result


def deployment_issues(environment=None, production=None, compose=False):
    env = os.environ if environment is None else environment
    issues = []
    def require(condition, setting, message):
        if not condition:
            issues.append(Issue(setting, message))
    production = env.get("APP_ENV") == "production" if production is None else production
    require(env.get("APP_ENV", "development") in ("development", "test", "production"), "APP_ENV", "Choose development, test, or production.")
    require(env.get("TELEMETRY_MODE", "simulation") in ("simulation", "live"), "TELEMETRY_MODE", "Choose simulation or live.")
    require(env.get("AUTH_MODE", "local") in ("local", "oidc"), "AUTH_MODE", "Choose local or oidc.")
    if production:
        require(env.get("APP_ENV") == "production", "APP_ENV", "Set APP_ENV=production for the hosted production deployment.")
        require(env.get("AUTH_MODE") == "oidc", "AUTH_MODE", "Production requires organisational sign-in (oidc).")
        try:
            database = make_url(env.get("DATABASE_URL", ""))
            postgres = database.get_backend_name() == "postgresql" and bool(database.database)
        except Exception:
            postgres = False
        require(postgres, "DATABASE_URL", "Supply a PostgreSQL connection URL; local SQLite is for the local demo.")
        require(env.get("INGESTION_WORKER_ENABLED", "true") == "true", "INGESTION_WORKER_ENABLED", "Enable the ingestion supervisor for this deployment.")
        origins = [item.strip() for item in env.get("CORS_ALLOWED_ORIGINS", "").split(",") if item.strip()]
        valid_origins = bool(origins) and all(https_url(origin) and urlsplit(origin).path == "" and not urlsplit(origin).query for origin in origins)
        require(valid_origins, "CORS_ALLOWED_ORIGINS", "Set exact HTTPS frontend origins without wildcards, paths or trailing slashes.")
        require(https_url(env.get("NEXT_PUBLIC_API_URL", "")), "NEXT_PUBLIC_API_URL", "Build the frontend with its public HTTPS API URL.")
        for setting in ("API_BIND_ADDRESS", "WEB_BIND_ADDRESS"):
            require(env.get(setting, "127.0.0.1") in ("127.0.0.1", "::1"), setting, "Keep the raw service port on loopback behind the HTTPS proxy.")
    if env.get("AUTH_MODE", "local") == "oidc":
        for setting in ("OIDC_ISSUER", "OIDC_JWKS_URL"):
            require(https_url(env.get(setting, "")), setting, "Configure the identity provider's HTTPS endpoint.")
        for setting in ("OIDC_CLIENT_ID", "OIDC_AUDIENCE"):
            value = env.get(setting, "")
            require(bool(value) and not value.startswith(("replace-", "your-")), setting, "Set the value registered with your identity provider.")
    else:
        require(usable_secret(env.get("SCADA_AUTH_SECRET", "")), "SCADA_AUTH_SECRET", "Provide a non-placeholder signing secret of at least 32 characters.")
        require(bool(env.get("SCADA_ADMIN_USERNAME")), "SCADA_ADMIN_USERNAME", "Set the local administrator username.")
        require(usable_secret(env.get("SCADA_ADMIN_PASSWORD", ""), 12), "SCADA_ADMIN_PASSWORD", "Set a non-placeholder local administrator password of at least 12 characters.")
    if production or env.get("TELEMETRY_MODE") == "live":
        require(usable_secret(env.get("INGESTION_API_KEY", "")), "INGESTION_API_KEY", "Set a non-placeholder ingestion credential of at least 32 characters.")
    webhook = env.get("ALARM_WEBHOOK_URL", "")
    if webhook:
        require(https_url(webhook), "ALARM_WEBHOOK_URL", "Use an HTTPS receiver without embedded user credentials or a fragment.")
        require(usable_secret(env.get("ALARM_WEBHOOK_SECRET", "")), "ALARM_WEBHOOK_SECRET", "Set a non-placeholder signing secret of at least 32 characters.")
    if compose:
        password = env.get("POSTGRES_PASSWORD", "")
        require(usable_secret(password, 16) and bool(re.fullmatch(r"[A-Za-z0-9_-]+", password)), "POSTGRES_PASSWORD", "Set a URL-safe, non-placeholder PostgreSQL password of at least 16 characters.")
        if production:
            require(bool(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", env.get("PUBLIC_DOMAIN", ""))), "PUBLIC_DOMAIN", "Supply the hostname served by the HTTPS proxy, without a scheme or path.")
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--production", action="store_true")
    parser.add_argument("--compose", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    env = load_environment_file(args.env_file)
    if args.compose and not env.get("DATABASE_URL") and env.get("POSTGRES_PASSWORD"):
        # Only used for offline checking. The generated URL is never printed.
        env["DATABASE_URL"] = f"postgresql+psycopg://equipment:{env['POSTGRES_PASSWORD']}@database:5432/equipment"
    issues = deployment_issues(env, production=args.production or env.get("APP_ENV") == "production", compose=args.compose)
    report = {"configuration_valid": not issues, "external_services_verified": False, "issues": [asdict(issue) for issue in issues]}
    if args.json:
        print(json.dumps(report, indent=2))
    elif issues:
        for issue in issues:
            print(f"{issue.setting}: {issue.message}")
    else:
        print("Configuration checks passed. External sign-in, DNS, TLS, notifications and hosting still require integration verification.")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
