import json
import os

import httpx
from jinja2 import Environment, FileSystemLoader
from sqlmodel import Session, select

from .models import Domain, Page, Proposal

CADDY_ADMIN_URL = os.environ.get("CADDY_ADMIN_URL", "http://caddy:2019")
ADMIN_DOMAIN = os.environ.get("ADMIN_DOMAIN", "panel.local.test")

_TEMPLATE_DIR = os.environ.get(
    "CADDY_TEMPLATE_DIR",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "caddy_templates"),
)
_env = Environment(loader=FileSystemLoader(_TEMPLATE_DIR), trim_blocks=True, lstrip_blocks=True)


class CaddySyncError(Exception):
    pass


def load_proxy_hosts() -> dict[str, dict[str, str]]:
    """Hostnames que no sirven landings sino otro backend.

    Vive en ``caddy_templates/proxy_hosts.json`` para poder cambiarlo sin
    reconstruir la imagen: el directorio está montado en el contenedor. Cada
    entrada es un upstream (string) o un objeto con ``upstream``,
    ``tls_server_name``, ``host`` y ``origin``; los dos primeros usan el
    hostname público por defecto. ``tls_server_name`` permite validar el
    certificado del upstream contra otro nombre (p. ej. un alias fuera del
    wildcard del origen), ``host`` fija el Host/X-Forwarded-Host que ve el
    backend y ``origin`` reescribe el Origin del request (Next valida que el
    Origin de una Server Action coincida con el Host).
    """
    path = os.path.join(_TEMPLATE_DIR, "proxy_hosts.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise CaddySyncError(f"{path} debe ser un objeto JSON host -> upstream")
    hosts = {}
    for hostname, value in data.items():
        if isinstance(value, str):
            value = {"upstream": value}
        if not isinstance(value, dict) or not value.get("upstream"):
            raise CaddySyncError(f"{path}: {hostname} necesita un upstream")
        hosts[str(hostname)] = {
            "upstream": str(value["upstream"]),
            "tls_server_name": str(value.get("tls_server_name", hostname)),
            "host": str(value.get("host", hostname)),
            "origin": str(value["origin"]) if value.get("origin") else None,
            "insecure": bool(value.get("insecure", False)),
        }
    return hosts


def build_caddyfile(session: Session) -> str:
    pages = list(session.exec(select(Page)))
    pages_with_domains = []
    page_hostnames = set()
    for page in pages:
        domains = list(session.exec(select(Domain).where(Domain.page_id == page.id)))
        page_hostnames.update(d.hostname for d in domains)
        if domains:
            pages_with_domains.append({"slug": page.slug, "domains": domains})

    proposal_hosts = {p.hostname for p in session.exec(select(Proposal))}
    # Dominios que solo publican propuestas (sin landing propia) necesitan su
    # propio site block. El del panel no se duplica.
    proposal_only_hosts = sorted(proposal_hosts - page_hostnames - {ADMIN_DOMAIN})

    tpl = _env.get_template("caddyfile.j2")
    return tpl.render(
        pages=pages_with_domains,
        proposal_hosts=proposal_hosts,
        proposal_only_hosts=proposal_only_hosts,
        admin_domain=ADMIN_DOMAIN,
        proxy_hosts=load_proxy_hosts(),
    )


def push_config(caddyfile_text: str) -> None:
    try:
        resp = httpx.post(
            f"{CADDY_ADMIN_URL}/load",
            content=caddyfile_text.encode(),
            headers={"Content-Type": "text/caddyfile"},
            timeout=10,
        )
    except httpx.HTTPError as exc:
        raise CaddySyncError(f"No se pudo contactar a Caddy: {exc}") from exc

    if resp.status_code >= 400:
        raise CaddySyncError(f"Caddy rechazó la config: {resp.text[:500]}")


def resync(session: Session) -> None:
    push_config(build_caddyfile(session))
