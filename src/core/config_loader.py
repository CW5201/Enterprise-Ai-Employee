"""Config loader - reads config/*.yaml into typed settings objects.

Phase 1 keeps this deliberately small: it loads ``settings.yaml`` and
``routing_rules.yaml`` into plain dataclasses with environment-variable
overrides.  Anything that touches secrets reads them from ``os.environ``
(never from the yaml files - the yaml uses ``${VAR}`` placeholders that
are resolved here).

Usage::

    from src.core.config_loader import get_settings
    settings = get_settings()
    print(settings.duckdb.path)
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml

from src.core.exceptions import ConfigError
from src.core.secret_refs import resolve_secret_reference

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_CONFIG_DIR = _PROJECT_ROOT / "config"

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-(.*?))?\}")


def _as_bool(value: Any, default: bool = False) -> bool:
    """Parse a YAML/env boolean without ``bool("false") is True`` surprises."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


def _as_list(value: Any, *, lower: bool = False) -> tuple[str, ...]:
    """Parse a YAML list or a comma-separated env string into a tuple.

    Empty entries are dropped.  Used by the Phase 6.1 SQL policy whitelists,
    where ``${SQL_POLICY_ALLOWED_TABLES:-}`` arrives as an empty string.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        items = [item.strip() for item in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = [str(item).strip() for item in value]
    else:
        items = [str(value).strip()]
    if lower:
        items = [item.lower() for item in items]
    return tuple(item for item in items if item)



def _parse_tool_overrides(value: Any) -> dict[str, dict[str, Any]]:
    """Normalise ``mcp.servers[].tool_overrides`` (Phase 2.3).

    Only ``risk_level`` and ``permissions`` are recognised; unknown fields are
    dropped so a typo cannot silently weaken governance.
    """
    if not isinstance(value, dict):
        return {}
    overrides: dict[str, dict[str, Any]] = {}
    for raw_name, raw_spec in value.items():
        name = str(raw_name or "").strip()
        if not name or not isinstance(raw_spec, dict):
            continue
        spec: dict[str, Any] = {}
        risk = str(raw_spec.get("risk_level", "") or "").strip().lower()
        if risk in {"low", "medium", "high"}:
            spec["risk_level"] = risk
        if isinstance(raw_spec.get("permissions"), list):
            spec["permissions"] = [str(p) for p in raw_spec["permissions"]]
        if spec:
            overrides[name] = spec
    return overrides


def _resolve_env(value: Any) -> Any:
    """Recursively replace ``${VAR}`` / ``${VAR:-default}`` with env values.

    Phase 6.4: a resolved string may also be a ``secret://`` / ``enc://``
    reference, which is resolved here so the YAML file never stores plaintext
    credentials.  Plain values keep the pre-6.4 behaviour exactly.
    """
    if isinstance(value, str):

        def _sub(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            found = os.environ.get(name)
            if found is not None:
                return found
            if default is not None:
                return default
            return ""

        return resolve_secret_reference(_ENV_VAR_RE.sub(_sub, value))
    if isinstance(value, dict):
        return {k: _resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env(v) for v in value]
    return value


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(
            f"Config file not found: {path}",
            details={"path": str(path)},
        )
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(
            f"Config file {path} did not parse to a mapping",
            details={"path": str(path)},
        )
    return cast(dict[str, Any], _resolve_env(data))


# ---------------------------------------------------------------------------
# Typed settings (Phase 1 only reads the sections it needs; the rest of the
# yaml is exposed via ``.raw`` for forward compatibility)
# ---------------------------------------------------------------------------


@dataclass
class DuckDBSettings:
    path: str = "data/duckdb/enterprise.duckdb"
    read_only: bool = True
    max_rows: int = 1000
    timeout_seconds: int = 30
    allow_ddl: bool = False
    allow_dml: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DuckDBSettings:
        return cls(
            path=str(d.get("path", cls.path)),
            read_only=bool(d.get("read_only", cls.read_only)),
            max_rows=int(d.get("max_rows", cls.max_rows)),
            timeout_seconds=int(d.get("timeout_seconds", cls.timeout_seconds)),
        )


@dataclass
class LLMSettings:
    provider: str = "qwen"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.2
    max_tokens: int = 2048
    timeout_seconds: int = 60
    max_retries: int = 2
    # Phase 5.1 Model Gateway (opt-in; disabled keeps Phase 1 behaviour).
    gateway_enabled: bool = False
    models: list[dict[str, Any]] = field(default_factory=list)
    routes: dict[str, Any] = field(default_factory=dict)
    max_tokens_per_call: int = 0
    max_cost_usd_per_task: float = 0.0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LLMSettings:
        raw_models = d.get("models") or []
        raw_routes = d.get("routes") or {}
        budget = d.get("budget") or {}
        return cls(
            provider=str(d.get("provider", cls.provider)),
            base_url=str(d.get("base_url", "")),
            api_key=str(d.get("api_key", "")),
            model=str(d.get("model", "")),
            temperature=float(d.get("temperature", cls.temperature)),
            max_tokens=int(d.get("max_tokens", cls.max_tokens)),
            timeout_seconds=int(d.get("timeout_seconds", cls.timeout_seconds)),
            max_retries=int(d.get("max_retries", cls.max_retries)),
            gateway_enabled=_as_bool(
                d.get("gateway_enabled", cls.gateway_enabled),
                cls.gateway_enabled,
            ),
            models=(
                [dict(item) for item in raw_models if isinstance(item, dict)]
                if isinstance(raw_models, list)
                else []
            ),
            routes=dict(raw_routes) if isinstance(raw_routes, dict) else {},
            max_tokens_per_call=int(
                budget.get("max_tokens_per_call", cls.max_tokens_per_call)
                or cls.max_tokens_per_call
            ),
            max_cost_usd_per_task=float(
                budget.get("max_cost_usd_per_task", cls.max_cost_usd_per_task)
                or cls.max_cost_usd_per_task
            ),
        )


@dataclass
class MilvusSettings:
    host: str = "localhost"
    port: int = 19530
    user: str = ""
    password: str = ""
    collection: str = "enterprise_knowledge"
    metric_type: str = "IP"
    index_type: str = "HNSW"
    index_dir: str = "data/kb_index"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MilvusSettings:
        return cls(
            host=str(d.get("host", cls.host)),
            port=int(d.get("port", cls.port)),
            user=str(d.get("user", "")),
            password=str(d.get("password", "")),
            collection=str(d.get("collection", cls.collection)),
            metric_type=str(d.get("metric_type", cls.metric_type)),
            index_type=str(d.get("index_type", cls.index_type)),
        )


@dataclass
class RagSettings:
    chunk_size: int = 512
    chunk_overlap: int = 64
    top_k: int = 5
    retrieval_mode: str = "hybrid"  # dense | bm25 | hybrid
    rrf_k: int = 60

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RagSettings:
        return cls(
            chunk_size=int(d.get("chunk_size", cls.chunk_size)),
            chunk_overlap=int(d.get("chunk_overlap", cls.chunk_overlap)),
            top_k=int(d.get("top_k", cls.top_k)),
            retrieval_mode=str(d.get("retrieval_mode", cls.retrieval_mode)),
            rrf_k=int(d.get("rrf_k", cls.rrf_k)),
        )


@dataclass
class Neo4jSettings:
    uri: str = "bolt://localhost:7687"
    username: str = "neo4j"
    password: str = ""
    database: str = "neo4j"
    enabled: bool = False
    max_connection_pool_size: int = 20
    query_timeout_seconds: int = 15
    allow_llm_generated_cypher: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Neo4jSettings:
        return cls(
            uri=str(d.get("uri", cls.uri)),
            username=str(d.get("username", d.get("user", cls.username))),
            password=str(d.get("password", cls.password)),
            database=str(d.get("database", cls.database)),
            enabled=bool(d.get("enabled", cls.enabled)),
            max_connection_pool_size=int(d.get("max_connection_pool_size", cls.max_connection_pool_size)),
            query_timeout_seconds=int(d.get("query_timeout_seconds", cls.query_timeout_seconds)),
            allow_llm_generated_cypher=bool(d.get("allow_llm_generated_cypher", cls.allow_llm_generated_cypher)),
        )


@dataclass
class VerificationSettings:
    """Tunable knobs for the Phase 4 claim-evidence verification engine.

    Mirrors the ``verification`` section of settings.yaml; consumed by
    :class:`src.core.claim_verifier.VerificationConfig`.  Thresholds must
    live here (config), never in business code.
    """

    enabled: bool = True
    min_support_score: float = 0.6
    support_threshold: float = 0.6
    semantic_threshold: float = 0.5
    numeric_tolerance: float = 0.01
    require_evidence: bool = True
    max_semantic_candidates: int = 5
    max_retry: int = 2
    on_failure: str = "retry"  # retry | correct | pass_with_warning

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> VerificationSettings:
        return cls(
            enabled=bool(d.get("enabled", cls.enabled)),
            min_support_score=float(d.get("min_support_score", d.get("support_threshold", cls.min_support_score))),
            support_threshold=float(d.get("support_threshold", cls.support_threshold)),
            semantic_threshold=float(d.get("semantic_threshold", cls.semantic_threshold)),
            numeric_tolerance=float(d.get("numeric_tolerance", cls.numeric_tolerance)),
            require_evidence=bool(d.get("require_evidence", cls.require_evidence)),
            max_semantic_candidates=int(d.get("max_semantic_candidates", cls.max_semantic_candidates)),
            max_retry=int(d.get("max_retry", cls.max_retry)),
            on_failure=str(d.get("on_failure", cls.on_failure)),
        )


@dataclass
class DatabaseSettings:
    """PostgreSQL infrastructure settings (Phase 1.1).

    ``DATABASE_URL`` overrides the discrete ``POSTGRES_*`` fields.  The
    password is read from the environment only; it is never written to
    ``settings.yaml`` and never logged.  ``enabled`` keeps the database
    dormant (health = ``not configured``) until a deployment opts in.
    """

    url: str = ""
    enabled: bool = False
    host: str = "localhost"
    port: int = 5432
    user: str = "eae"
    password: str = ""
    name: str = "eae"
    pool_size: int = 5
    max_overflow: int = 5
    pool_timeout_seconds: int = 30
    pool_recycle_seconds: int = 1800
    pool_pre_ping: bool = True
    connect_timeout_seconds: int = 5
    echo: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DatabaseSettings:
        return cls(
            url=str(d.get("url", "") or ""),
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            host=str(d.get("host", cls.host) or cls.host),
            port=int(d.get("port", cls.port) or cls.port),
            user=str(d.get("user", cls.user) or cls.user),
            password=str(d.get("password", "") or ""),
            name=str(d.get("name", d.get("database", cls.name)) or cls.name),
            pool_size=int(d.get("pool_size", cls.pool_size) or cls.pool_size),
            max_overflow=int(d.get("max_overflow", cls.max_overflow) or cls.max_overflow),
            pool_timeout_seconds=int(
                d.get("pool_timeout_seconds", cls.pool_timeout_seconds)
                or cls.pool_timeout_seconds
            ),
            pool_recycle_seconds=int(
                d.get("pool_recycle_seconds", cls.pool_recycle_seconds)
                or cls.pool_recycle_seconds
            ),
            pool_pre_ping=_as_bool(d.get("pool_pre_ping"), cls.pool_pre_ping),
            connect_timeout_seconds=int(
                d.get("connect_timeout_seconds", cls.connect_timeout_seconds)
                or cls.connect_timeout_seconds
            ),
            echo=_as_bool(d.get("echo"), cls.echo),
        )

    @property
    def configured(self) -> bool:
        """True when a deployment explicitly enabled or supplied a URL."""
        return self.enabled or bool(self.url)


@dataclass
class PersistenceSettings:
    """Task / Report / Audit persistence backend selection (Phase 1.2 / 1.4).

    ``memory`` keeps the Phase 6 behaviour exactly (process-local dicts).
    ``postgres`` mirrors writes to PostgreSQL and prefers PostgreSQL reads,
    falling back to memory if the database is unavailable.  All default to
    ``memory`` so an existing deployment is unaffected until it opts in.
    """

    task_store: str = "memory"
    report_store: str = "memory"
    audit_store: str = "memory"
    evaluation_store: str = "memory"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PersistenceSettings:
        return cls(
            task_store=str(d.get("task_store", cls.task_store) or cls.task_store).strip().lower(),
            report_store=str(
                d.get("report_store", cls.report_store) or cls.report_store
            ).strip().lower(),
            audit_store=str(
                d.get("audit_store", cls.audit_store) or cls.audit_store
            ).strip().lower(),
            evaluation_store=str(
                d.get("evaluation_store", cls.evaluation_store)
                or cls.evaluation_store
            ).strip().lower(),
        )


@dataclass
class ObjectStorageSettings:
    """MinIO / S3-compatible report object storage (Phase 1.7).

    Disabled by default: report Markdown stays in memory / PostgreSQL until a
    deployment explicitly opts in.  Credentials come from the environment and
    are never written to ``settings.yaml`` or logs.
    """

    enabled: bool = False
    endpoint: str = "127.0.0.1:9000"
    access_key: str = ""
    secret_key: str = ""
    bucket: str = "eae-reports"
    secure: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ObjectStorageSettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            endpoint=str(d.get("endpoint", cls.endpoint) or cls.endpoint).strip(),
            access_key=str(d.get("access_key", "") or ""),
            secret_key=str(d.get("secret_key", "") or ""),
            bucket=str(d.get("bucket", cls.bucket) or cls.bucket).strip(),
            secure=_as_bool(d.get("secure"), cls.secure),
        )

    @property
    def configured(self) -> bool:
        return bool(
            self.enabled
            and self.endpoint
            and self.access_key
            and self.secret_key
            and self.bucket
        )


@dataclass
class AuthSettings:
    """Local authentication / RBAC foundation (Phase 1.6).

    ``mode`` controls enforcement:

    - ``off``      — no authentication required (default; existing behaviour)
    - ``optional`` — anonymous requests pass, but a supplied token is validated
                     and permission checks still apply
    - ``required`` — every non-exempt ``/api/*`` request needs a valid token

    Phase 1.6 uses opaque bearer tokens stored as SHA-256 hashes in PostgreSQL;
    the surface is OIDC/JWT-ready but does not add a crypto dependency.
    """

    mode: str = "off"
    access_ttl_minutes: int = 60

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AuthSettings:
        mode = str(d.get("mode", cls.mode) or cls.mode).strip().lower()
        if mode not in {"off", "optional", "required"}:
            mode = "off"
        return cls(
            mode=mode,
            access_ttl_minutes=int(
                d.get("access_ttl_minutes", cls.access_ttl_minutes)
                or cls.access_ttl_minutes
            ),
        )

    @property
    def enabled(self) -> bool:
        return self.mode != "off"


@dataclass
class MCPServerSettings:
    """One configured MCP server (Phase 2.1).

    ``transport`` is ``stdio`` (spawn ``command``) or ``http`` (Streamable
    HTTP ``url``).  Disabled by default through :class:`MCPSettings`.
    """

    name: str = ""
    transport: str = "stdio"
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    url: str = ""
    enabled: bool = True
    timeout_seconds: int = 30
    max_retries: int = 0
    risk_level: str = "low"
    permissions: list[str] = field(default_factory=list)
    # Per-tool overrides (Phase 2.3), e.g. a mostly read-only server whose
    # ``send_email`` / ``create_task`` tools are high risk.  Shape:
    # ``{"send_email": {"risk_level": "high", "permissions": ["tasks:write"]}}``
    tool_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MCPServerSettings:
        transport = str(d.get("transport", "stdio") or "stdio").strip().lower()
        if transport == "streamable_http":
            transport = "http"
        if transport not in {"stdio", "http"}:
            transport = "stdio"
        risk = str(d.get("risk_level", "low") or "low").strip().lower()
        if risk not in {"low", "medium", "high"}:
            risk = "low"
        raw_args = d.get("args") or []
        raw_env = d.get("env") or {}
        raw_perms = d.get("permissions") or []
        return cls(
            name=str(d.get("name", "") or "").strip(),
            transport=transport,
            command=str(d.get("command", "") or ""),
            args=[str(a) for a in raw_args] if isinstance(raw_args, list) else [],
            env=(
                {str(k): str(v) for k, v in raw_env.items()}
                if isinstance(raw_env, dict)
                else {}
            ),
            cwd=str(d.get("cwd", "") or ""),
            url=str(d.get("url", "") or ""),
            enabled=_as_bool(d.get("enabled"), True),
            timeout_seconds=int(d.get("timeout_seconds", 30) or 30),
            max_retries=int(d.get("max_retries", 0) or 0),
            risk_level=risk,
            permissions=(
                [str(p) for p in raw_perms]
                if isinstance(raw_perms, list)
                else []
            ),
            tool_overrides=_parse_tool_overrides(d.get("tool_overrides")),
        )


@dataclass
class MCPSettings:
    """MCP Tool Center settings (Phase 2.1).

    ``enabled`` is **off** by default so an existing deployment never spawns a
    subprocess or makes an outbound HTTP call.  Servers are configured as a
    list; a server needs ``command`` (stdio) or ``url`` (http).
    """

    enabled: bool = False
    health_cache_seconds: int = 30
    discovery_cache_seconds: int = 60
    failure_threshold: int = 3
    circuit_cooldown_seconds: int = 30
    servers: list[MCPServerSettings] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MCPSettings:
        raw_servers = d.get("servers") or []
        servers = [
            MCPServerSettings.from_dict(item)
            for item in raw_servers
            if isinstance(item, dict)
        ]
        servers = [server for server in servers if server.name]
        return cls(
            enabled=_as_bool(d.get("enabled"), False),
            health_cache_seconds=int(d.get("health_cache_seconds", 30) or 30),
            discovery_cache_seconds=int(
                d.get("discovery_cache_seconds", 60) or 60
            ),
            failure_threshold=int(d.get("failure_threshold", 3) or 3),
            circuit_cooldown_seconds=int(
                d.get("circuit_cooldown_seconds", 30) or 30
            ),
            servers=servers,
        )

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.servers)


@dataclass
class SkillSettings:
    """Enterprise Skill Center settings (Phase 3.1).

    Disabled by default, mirroring the MCP center: an existing deployment gains
    no new execution surface until it opts in.  When enabled, the four built-in
    skills are registered and the ``/api/skills`` routes become live.
    """

    enabled: bool = False
    max_steps: int = 20
    default_timeout_seconds: int = 60
    audit_limit: int = 1000
    allow_unpublished: bool = False
    # Phase 4.1: human-in-the-loop approval queue.  ``memory`` keeps the queue
    # process-local (default, no new infrastructure); ``postgres`` persists it
    # across requests and restarts when a database is configured.
    approval_store: str = "memory"
    approval_expiry_seconds: int = 86400
    four_eyes: bool = True

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SkillSettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            max_steps=int(d.get("max_steps", cls.max_steps) or cls.max_steps),
            default_timeout_seconds=int(
                d.get("default_timeout_seconds", cls.default_timeout_seconds)
                or cls.default_timeout_seconds
            ),
            audit_limit=int(d.get("audit_limit", cls.audit_limit) or cls.audit_limit),
            allow_unpublished=_as_bool(
                d.get("allow_unpublished"), cls.allow_unpublished,
            ),
            approval_store=str(
                d.get("approval_store", cls.approval_store)
                or cls.approval_store
            ).strip().lower(),
            approval_expiry_seconds=int(
                d.get("approval_expiry_seconds", cls.approval_expiry_seconds)
                or cls.approval_expiry_seconds
            ),
            four_eyes=_as_bool(d.get("four_eyes"), cls.four_eyes),
        )

    @property
    def configured(self) -> bool:
        return bool(self.enabled)


@dataclass
class WorkflowSettings:
    """Resumable workflow settings (Phase 4.2).

    Disabled by default, matching the Skill Center.  When enabled, the built-in
    workflows are registered and ``/api/workflows`` becomes live.

    - ``store`` selects where runs / events live (``memory`` default).
    - ``checkpointer`` selects the LangGraph saver: ``memory`` is resumable
      within the current process; ``postgres`` survives a restart (requires a
      configured database and ``store=postgres`` for approvals / runs too).
    """

    enabled: bool = False
    store: str = "memory"
    checkpointer: str = "memory"
    max_steps: int = 50
    event_limit: int = 2000

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> WorkflowSettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            store=str(d.get("store", cls.store) or cls.store).strip().lower(),
            checkpointer=str(
                d.get("checkpointer", cls.checkpointer) or cls.checkpointer
            ).strip().lower(),
            max_steps=int(d.get("max_steps", cls.max_steps) or cls.max_steps),
            event_limit=int(
                d.get("event_limit", cls.event_limit) or cls.event_limit
            ),
        )

    @property
    def configured(self) -> bool:
        return bool(self.enabled)


@dataclass
class TraceSettings:
    """Agent Trace / cost aggregation settings (Phase 5.2).

    Disabled by default.  ``store`` selects the trace repository: ``memory``
    keeps records in-process (capped), ``postgres`` persists them and requires a
    configured database.  Reads and writes are no-ops while disabled.
    """

    enabled: bool = False
    store: str = "memory"
    max_records: int = 5000

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraceSettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            store=str(d.get("store", cls.store) or cls.store).strip().lower(),
            max_records=int(
                d.get("max_records", cls.max_records) or cls.max_records
            ),
        )

    @property
    def configured(self) -> bool:
        return bool(self.enabled)


@dataclass
class SQLPolicySettings:
    """SQL AST policy settings (Phase 6.1).

    Enabled by default: the regex guard in ``sql_executor`` stays as the first
    line of defence, and the policy adds a real parser on top.  Empty
    ``allowed_tables`` / ``allowed_columns`` mean "no whitelist", preserving the
    existing behaviour; ``0`` disables a numeric budget.
    """

    enabled: bool = True
    allowed_tables: tuple[str, ...] = ()
    allowed_columns: tuple[str, ...] = ()
    denied_tables: tuple[str, ...] = ("sqlite_master",)
    max_joins: int = 12
    max_projections: int = 100
    max_length: int = 20000
    max_set_operations: int = 10
    allow_set_operations: bool = True

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SQLPolicySettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            allowed_tables=_as_list(d.get("allowed_tables"), lower=True),
            allowed_columns=_as_list(d.get("allowed_columns"), lower=True),
            denied_tables=_as_list(
                d.get("denied_tables", cls.denied_tables), lower=True,
            ),
            max_joins=int(d.get("max_joins", cls.max_joins) or 0),
            max_projections=int(
                d.get("max_projections", cls.max_projections) or 0
            ),
            max_length=int(d.get("max_length", cls.max_length) or 0),
            max_set_operations=int(
                d.get("max_set_operations", cls.max_set_operations) or 0
            ),
            allow_set_operations=_as_bool(
                d.get("allow_set_operations"), cls.allow_set_operations,
            ),
        )


@dataclass
class PromptSafetySettings:
    """Prompt-injection defence settings (Phase 6.2).

    Enabled by default.  The helper wraps tool output in untrusted boundaries
    and appends the instruction hierarchy to system prompts.  Setting
    ``enabled=false`` restores the pre-6.2 prompt shape exactly.
    """

    enabled: bool = True
    detect_injection: bool = True
    max_untrusted_chars: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PromptSafetySettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            detect_injection=_as_bool(
                d.get("detect_injection"), cls.detect_injection,
            ),
            max_untrusted_chars=int(
                d.get("max_untrusted_chars", cls.max_untrusted_chars) or 0
            ),
        )


@dataclass
class PIISettings:
    """Unified PII redaction settings (Phase 6.3).

    Enabled by default.  Masks clear-shaped identifiers (e-mail, mobile
    number, ID card, bank card, IPv4) and credential-like dictionary keys on
    logs, API projections, reports and exports.  ``enabled=false`` restores
    pre-6.3 output byte-for-byte.
    """

    enabled: bool = True
    redact_email: bool = True
    redact_phone: bool = True
    redact_id_card: bool = True
    redact_bank_card: bool = True
    redact_ip: bool = True
    redact_secrets: bool = True
    redact_logs: bool = True

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PIISettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            redact_email=_as_bool(d.get("redact_email"), cls.redact_email),
            redact_phone=_as_bool(d.get("redact_phone"), cls.redact_phone),
            redact_id_card=_as_bool(
                d.get("redact_id_card"), cls.redact_id_card,
            ),
            redact_bank_card=_as_bool(
                d.get("redact_bank_card"), cls.redact_bank_card,
            ),
            redact_ip=_as_bool(d.get("redact_ip"), cls.redact_ip),
            redact_secrets=_as_bool(
                d.get("redact_secrets"), cls.redact_secrets,
            ),
            redact_logs=_as_bool(d.get("redact_logs"), cls.redact_logs),
        )


@dataclass
class RateLimitSettings:
    """Process-local API rate limiting (Phase 6.4).

    Disabled by default because ``429`` responses are an observable behaviour
    change; deployments opt in with ``RATE_LIMIT_ENABLED=true``.
    """

    enabled: bool = False
    requests: int = 120
    window_seconds: float = 60.0
    burst: int = 0
    key_by: str = "token"
    include_paths: tuple[str, ...] = ("/api",)
    exclude_paths: tuple[str, ...] = (
        "/health",
        "/docs",
        "/openapi.json",
        "/redoc",
        "/api/auth",
    )
    trust_forwarded_for: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RateLimitSettings:
        return cls(
            enabled=_as_bool(d.get("enabled"), cls.enabled),
            requests=max(int(d.get("requests", cls.requests) or cls.requests), 1),
            window_seconds=float(
                d.get("window_seconds", cls.window_seconds) or cls.window_seconds
            ),
            burst=max(int(d.get("burst", cls.burst) or 0), 0),
            key_by=str(d.get("key_by", cls.key_by) or cls.key_by).strip().lower(),
            include_paths=_as_list(d.get("include_paths"), lower=False)
            or cls.include_paths,
            exclude_paths=_as_list(d.get("exclude_paths"), lower=False)
            or cls.exclude_paths,
            trust_forwarded_for=_as_bool(
                d.get("trust_forwarded_for"), cls.trust_forwarded_for,
            ),
        )


@dataclass
class EvaluationSettings:
    """Evaluation Center run settings (Phase 6.5).

    The Phase 5 artifacts feed ``GET /api/evaluation/summary``; this section
    controls the *task-ified* runs added in Phase 6.5.  Runs default to the
    deterministic offline harness so a workbench without a live model can
    still exercise the real pipeline, and they are capped to keep a single run
    cheap.  ``run_dataset_path`` is server-side only: the API never accepts a
    caller-supplied path, which would turn the endpoint into a file read.
    """

    run_dataset_path: str = "data/eval/enterprise_tasks.jsonl"
    run_default_system: str = "A_full"
    run_default_limit: int = 25
    run_max_limit: int = 500
    run_offline: bool = True
    run_keep: int = 100

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EvaluationSettings:
        default_limit = max(
            int(d.get("run_default_limit", cls.run_default_limit) or 0), 1,
        )
        return cls(
            run_dataset_path=str(
                d.get("run_dataset_path", cls.run_dataset_path)
                or cls.run_dataset_path
            ),
            run_default_system=str(
                d.get("run_default_system", cls.run_default_system)
                or cls.run_default_system
            ),
            run_default_limit=default_limit,
            run_max_limit=max(
                int(d.get("run_max_limit", cls.run_max_limit) or 0),
                default_limit,
            ),
            run_offline=_as_bool(d.get("run_offline"), cls.run_offline),
            run_keep=max(int(d.get("run_keep", cls.run_keep) or 0), 1),
        )


@dataclass
class Settings:
    """Typed view over config/settings.yaml + routing_rules.yaml."""

    app: dict[str, Any] = field(default_factory=dict)
    llm: LLMSettings = field(default_factory=LLMSettings)
    milvus: MilvusSettings = field(default_factory=MilvusSettings)
    rag: RagSettings = field(default_factory=RagSettings)
    duckdb: DuckDBSettings = field(default_factory=DuckDBSettings)
    neo4j: Neo4jSettings = field(default_factory=Neo4jSettings)
    database: DatabaseSettings = field(default_factory=DatabaseSettings)
    persistence: PersistenceSettings = field(default_factory=PersistenceSettings)
    object_storage: ObjectStorageSettings = field(
        default_factory=ObjectStorageSettings
    )
    auth: AuthSettings = field(default_factory=AuthSettings)
    mcp: MCPSettings = field(default_factory=MCPSettings)
    skills: SkillSettings = field(default_factory=SkillSettings)
    workflows: WorkflowSettings = field(default_factory=WorkflowSettings)
    trace: TraceSettings = field(default_factory=TraceSettings)
    sql_policy: SQLPolicySettings = field(default_factory=SQLPolicySettings)
    prompt_safety: PromptSafetySettings = field(
        default_factory=PromptSafetySettings
    )
    pii_redaction: PIISettings = field(default_factory=PIISettings)
    rate_limit: RateLimitSettings = field(default_factory=RateLimitSettings)
    evaluation: EvaluationSettings = field(default_factory=EvaluationSettings)
    routing: dict[str, Any] = field(default_factory=dict)
    verification: VerificationSettings = field(default_factory=VerificationSettings)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        """Resolve DuckDB path relative to the project root."""
        p = Path(self.duckdb.path)
        return p if p.is_absolute() else _PROJECT_ROOT / p


def get_settings(config_dir: Path | None = None) -> Settings:
    """Load settings.yaml and routing_rules.yaml once per process."""
    config_dir = config_dir or _CONFIG_DIR
    settings_raw = _load_yaml(config_dir / "settings.yaml")
    routing_raw = _load_yaml(config_dir / "routing_rules.yaml")

    def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
        value = raw.get(key, {})
        if not isinstance(value, dict):
            raise ConfigError(
                f"Section '{key}' in settings.yaml is not a mapping",
                details={"section": key},
            )
        return cast(dict[str, Any], value)

    return Settings(
        app=_section(settings_raw, "app"),
        llm=LLMSettings.from_dict(_section(settings_raw, "llm")),
        milvus=MilvusSettings.from_dict(_section(settings_raw, "milvus")),
        rag=RagSettings.from_dict(_section(settings_raw, "rag")),
        duckdb=DuckDBSettings.from_dict(_section(settings_raw, "duckdb")),
        neo4j=Neo4jSettings.from_dict(_section(settings_raw, "neo4j")),
        database=DatabaseSettings.from_dict(_section(settings_raw, "database")),
        persistence=PersistenceSettings.from_dict(_section(settings_raw, "persistence")),
        object_storage=ObjectStorageSettings.from_dict(
            _section(settings_raw, "object_storage")
        ),
        auth=AuthSettings.from_dict(_section(settings_raw, "auth")),
        mcp=MCPSettings.from_dict(_section(settings_raw, "mcp")),
        skills=SkillSettings.from_dict(_section(settings_raw, "skills")),
        workflows=WorkflowSettings.from_dict(_section(settings_raw, "workflows")),
        trace=TraceSettings.from_dict(_section(settings_raw, "trace")),
        sql_policy=SQLPolicySettings.from_dict(
            _section(settings_raw, "sql_policy"),
        ),
        prompt_safety=PromptSafetySettings.from_dict(
            _section(settings_raw, "prompt_safety"),
        ),
        pii_redaction=PIISettings.from_dict(
            _section(settings_raw, "pii_redaction"),
        ),
        rate_limit=RateLimitSettings.from_dict(
            _section(settings_raw, "rate_limit"),
        ),
        evaluation=EvaluationSettings.from_dict(
            _section(settings_raw, "evaluation"),
        ),
        routing=routing_raw,
        verification=VerificationSettings.from_dict(_section(settings_raw, "verification")),
        raw=settings_raw,
    )


@dataclass
class RoutingRules:
    """Typed view over config/routing_rules.yaml (Phase 1 subset)."""

    default_strategy: str = "clarify"
    min_confidence: float = 0.6
    intent_tools: dict[str, list[str]] = field(default_factory=dict)
    intent_descriptions: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_rules(cls, rules: dict[str, object]) -> RoutingRules:
        intent_entries = rules.get("intent") or []
        intent_tools: dict[str, list[str]] = {}
        intent_desc: dict[str, str] = {}
        if isinstance(intent_entries, list):
            for entry in intent_entries:
                if isinstance(entry, dict) and "name" in entry:
                    name = str(entry["name"])
                    tools = entry.get("tools") or []
                    intent_tools[name] = [str(t) for t in tools] if isinstance(tools, list) else []
                    intent_desc[name] = str(entry.get("description", ""))
        route = rules.get("route") or {}
        route = route if isinstance(route, dict) else {}
        return cls(
            default_strategy=str(route.get("default_strategy", cls.default_strategy)),
            min_confidence=float(route.get("min_confidence", cls.min_confidence)),
            intent_tools=intent_tools,
            intent_descriptions=intent_desc,
        )


def get_routing_rules(settings: Settings | None = None) -> RoutingRules:
    """Load routing rules; reuses an already-loaded Settings if provided."""
    settings = settings or get_settings()
    return RoutingRules.from_rules(settings.routing)


__all__ = [
    "AuthSettings",
    "DatabaseSettings",
    "ObjectStorageSettings",
    "DuckDBSettings",
    "LLMSettings",
    "MilvusSettings",
    "Neo4jSettings",
    "PersistenceSettings",
    "RagSettings",
    "RoutingRules",
    "Settings",
    "SkillSettings",
    "VerificationSettings",
    "get_routing_rules",
    "get_settings",
]
