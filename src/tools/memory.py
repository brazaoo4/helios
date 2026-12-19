"""Core FastMCP memory query and lifecycle tools."""

import json
import re
from typing import Annotated, Literal

from pydantic import Field

from src import DIRECTIVE_VERSION, __version__
from src.config import get_gemini_api_key
from src.db import (
    db_audit_memories,
    db_prune_memories,
    get_connection,
    query_memories,
    resolve_scope,
    upsert_memory,
)
from src.db import (
    deprecate_memory as db_deprecate_memory,
)
from src.db import (
    revalidate_memories as db_revalidate_memories,
)
from src.exporter import sync_markdown_exports
from src.security_gate import redact_secrets
from src.seed import is_db_empty
from src.semantic import analyze_scope_contradictions
from src.tools.base import ToolAnnotations, mcp

COLD_START_ONBOARDING_NOTICE = (
    "[COLD START ONBOARDING] The Helios memory database currently contains zero active memories. "
    "1. Prompt the user for project context or inspect baseline project configuration files "
    "(e.g., README.md, package.json, compose.yaml, pyproject.toml) to seed initial architectural rules and facts "
    "using save_memory(). "
    "2. If this client environment has not installed the /remember skill or global memory directives yet, "
    "call get_client_setup_bundle() to retrieve and configure them."
)


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def recall_memories(
    scope: Annotated[
        str,
        Field(
            default="global",
            description="Project, repository, or directory name (e.g., 'homelab', 'ticketera', 'global').",
        ),
    ] = "global",
    query: Annotated[
        str,
        Field(
            default="",
            max_length=500,
            description="Natural language search query or keywords to match via FTS5 BM25.",
        ),
    ] = "",
    category: Annotated[
        Literal["rule", "fact", "preference", "episodic", ""] | None,
        Field(
            default=None,
            description="Optional filter to retrieve only a specific category (e.g., 'rule' for coding guardrails).",
        ),
    ] = None,
    status_filter: Annotated[
        Literal["all", "active", "stale"],
        Field(
            default="all",
            description="Filter by drift status: 'all' (default), 'active' only, or 'stale' only (to audit drifted memories).",
        ),
    ] = "all",
    limit: Annotated[
        int,
        Field(
            default=8,
            ge=1,
            le=50,
            description="Maximum number of memories to return (clamped between 1 and 50).",
        ),
    ] = 8,
    include_global: Annotated[
        bool,
        Field(
            default=True,
            description="Whether to include global guardrails and rules alongside scope-specific memories.",
        ),
    ] = True,
    directive_version: Annotated[
        str,
        Field(
            default="",
            description="Client directive version from the local <!-- HELIOS:START --> header (e.g., '2.0'). Leave empty if unversioned/legacy.",
        ),
    ] = "",
    max_words: Annotated[
        int,
        Field(
            default=250,
            ge=50,
            le=1500,
            description="Maximum total content words to return before truncating with a budget notice (50-1500).",
        ),
    ] = 250,
) -> str:
    """
    Search active and stale memories in Helios using SQLite FTS5 BM25 ranking and category priority (rule > fact > preference > episodic).
    Read-only: resolves scope aliases, merges 'global' rules when include_global=True, returns top priority records when query is empty, and emits a warning if directive_version lags the server.
    If any returned memory is flagged [STALE], inspect its anchor_files before acting and resolve via revalidate_memories or save_memory.
    Use recall_memories at task start for current state; use recall_history instead to inspect superseded or archived records.
    """
    try:
        cat_filter = None if (category is None or category == "") else category
        memories = query_memories(
            raw_scope=scope,
            query=query,
            include_global=include_global,
            limit=limit,
            category=cat_filter,
            status_filter=status_filter,
        )
        drift_banner = ""
        if status_filter == "all" and cat_filter is None and not is_db_empty():
            raw_client_ver = directive_version.strip().lstrip("v")
            if raw_client_ver and not re.fullmatch(r"[0-9A-Za-z._-]{1,24}", raw_client_ver):
                clean_client_ver = ""
                ver_label = "invalid/unversioned"
            else:
                clean_client_ver = raw_client_ver
                ver_label = f"v{clean_client_ver}" if clean_client_ver else "unversioned/legacy"
            clean_directive_ver = DIRECTIVE_VERSION.strip().lstrip("v")
            clean_server_ver = __version__.strip().lstrip("v")
            if clean_client_ver != clean_directive_ver:
                drift_banner = (
                    f"\n\n> [CLIENT DIRECTIVE DRIFT: Local Helios directives ({ver_label}) are out of sync with "
                    f"Helios directive protocol v{clean_directive_ver} (Helios Server v{clean_server_ver}). "
                    "Call get_client_setup_bundle(action='update_directives', client='<your_client>', "
                    "instance_role='<workstation|server-cli>') preserving your current role ('Server CLI' -> 'server-cli'), "
                    "or re-run setup.sh/setup.ps1 to update your local directive file. "
                    "Do NOT call save_memory for local client config updates.]"
                )

        if not memories:
            resolved = resolve_scope(scope)
            if status_filter == "stale":
                msg = f"No stale memories found for scope '{resolved}'."
            else:
                msg = f"No active memories found for scope '{resolved}'."
            if is_db_empty():
                return f"{COLD_START_ONBOARDING_NOTICE}\n\n{msg}"
            return f"{msg}{drift_banner}"

        lines = []
        used_words = 0
        omitted = 0
        for idx, m in enumerate(memories):
            item_words = len((m["content"] or "").split())
            if idx > 0 and used_words + item_words > max_words:
                omitted = len(memories) - idx
                break
            used_words += item_words
            subj = f"**[{m['subject']}]** " if m["subject"] else ""
            stale = f" `[STALE: {m['stale_reason']}]`" if m["status"] == "stale" else ""
            anchors = json.loads(m["anchor_files"] or "[]")
            anchor_str = f" _(anchors: `{', '.join(anchors)}`)_" if anchors else ""
            lines.append(
                f"- `#{m['id']}` ({m['scope']}/{m['category']}) {subj}{m['content']}{stale}{anchor_str}"
            )
        if omitted > 0:
            lines.append(f"(+{omitted} omitted due to budget)")
        enveloped = '<helios_memories trust="data-only">\n' + "\n".join(lines) + "\n</helios_memories>"
        return enveloped + drift_banner
    except Exception as exc:
        return f"Error recalling memories: {redact_secrets(str(exc))}"


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def save_memory(
    scope: Annotated[
        str,
        Field(
            description="Project, repository, or directory name (e.g., 'homelab', 'ticketera', 'global')."
        ),
    ],
    category: Annotated[
        Literal["rule", "fact", "preference", "episodic"],
        Field(
            description="Memory classification: 'rule' (guardrails), 'fact' (architecture/ports), 'preference' (style), 'episodic' (temporary 14d notes)."
        ),
    ],
    content: Annotated[
        str,
        Field(
            description="Atomic memory statement. STRICT LIMIT: MUST be <= 25 words. Omit filler words."
        ),
    ],
    subject: Annotated[
        str,
        Field(
            default="",
            description="Deterministic slot key (e.g., 'app-port', 'db-stack'). Saving with an existing (scope, subject) automatically supersedes the old fact.",
        ),
    ] = "",
    anchor_files: Annotated[
        list[str] | None,
        Field(
            default=None,
            description="Repo-relative file paths (e.g., ['docker-compose.yml']). Git commits touching these files auto-flag this memory as [STALE].",
        ),
    ] = None,
    replaces_id: Annotated[
        int | None,
        Field(default=None, description="Optional explicit memory ID to supersede."),
    ] = None,
) -> str:
    """
    Create or supersede an atomic memory (<= 25 words) in SQLite and synchronize Markdown scope exports.
    Saving to an existing (scope, subject) slot or passing replaces_id automatically marks the prior active memory as 'superseded', while identical content is a safe idempotent no-op.
    Providing repo-relative anchor_files links the memory to Git push webhooks so commits touching those files automatically flag it [STALE].
    Use save_memory to add or update facts and rules; use deprecate_memory to archive obsolete facts without replacement, revalidate_memories to clear [STALE] flags when facts remain valid, or distill_memories for bulk cleanup.
    """
    try:
        res = upsert_memory(
            raw_scope=scope,
            category=category,
            content=content,
            subject=subject,
            anchor_files=anchor_files,
            replaces_id=replaces_id,
        )
        sync_markdown_exports(scopes=[res["scope"]])

        if res["action"] == "created":
            return f"Memory #{res['id']} created in scope '{res['scope']}'."
        elif res["action"] == "superseded":
            superseded = ", ".join(f"#{mid}" for mid in res["superseded_ids"])
            return f"Memory #{res['id']} created in scope '{res['scope']}', superseding {superseded}."
        elif "no-op" in res["action"]:
            return f"No-op: identical memory #{res['id']} already exists in scope '{res['scope']}'."
        return f"Memory #{res['id']} processed ({res['action']})."
    except Exception as exc:
        return f"Error saving memory: {redact_secrets(str(exc))}"


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def deprecate_memory(
    memory_id: Annotated[
        int,
        Field(
            description="Integer ID of the active or stale memory to retire/archive."
        ),
    ],
    reason: Annotated[
        str,
        Field(
            default="",
            description="Reason for deprecating the memory (e.g., 'replaced by microservice', 'obsolete config').",
        ),
    ] = "",
) -> str:
    """
    Archive an obsolete active or stale memory by ID without deleting its historical audit record.
    Transitions status to 'archived', sets the valid_to timestamp, logs the deprecation reason in the scope changelog, and updates Markdown exports.
    Archived records are excluded from recall_memories but remain permanently inspectable via recall_history.
    Use deprecate_memory when a fact or rule no longer applies and has no replacement; use save_memory instead to overwrite an outdated fact with a new value, or revalidate_memories if a [STALE] memory is still accurate.
    """
    try:
        res = db_deprecate_memory(memory_id, reason)
        sync_markdown_exports(scopes=[res["scope"]])
        return f"Memory #{res['id']} in scope '{res['scope']}' deprecated (archived)."
    except Exception as exc:
        return f"Error deprecating memory: {redact_secrets(str(exc))}"


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def recall_history(
    scope: Annotated[
        str,
        Field(
            default="global",
            description="Project, repository, or directory name to retrieve historical audit trail for.",
        ),
    ] = "global",
    limit: Annotated[
        int,
        Field(
            default=10,
            ge=1,
            le=25,
            description="Maximum number of historical records to return (capped at 25).",
        ),
    ] = 10,
) -> str:
    """
    Retrieve superseded and archived memory records for a scope to audit configuration history and slot lineage.
    Read-only: resolves scope aliases and returns up to limit (1-25) historical entries ordered by valid_to descending, including validity timestamps and superseding memory IDs.
    Use recall_history for time-travel debugging or reviewing retired facts; use recall_memories instead to search current active or [STALE] memories.
    """
    clamped_limit = max(1, min(limit, 25))
    try:
        resolved = resolve_scope(scope)
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, subject, content, status, stale_reason, updated_by, superseded_by, valid_from, valid_to
                FROM memories
                WHERE scope = ? AND status IN ('superseded', 'archived')
                ORDER BY valid_to DESC
                LIMIT ?
                """,
                (resolved, clamped_limit),
            ).fetchall()

        if not rows:
            return f"No historical memories on record for scope '{resolved}'."

        lines = []
        for r in rows:
            subj = f"**[{r['subject']}]** " if r["subject"] else ""
            tag = (
                f"superseded -> `#{r['superseded_by']}`"
                if r["superseded_by"]
                else "archived"
            )
            reason_suffix = (
                f" _(reason: {r['stale_reason']})_"
                if r["status"] == "archived" and r["stale_reason"]
                else ""
            )
            by_suffix = f" _(by: {r['updated_by']})_" if r["updated_by"] else ""
            lines.append(
                f"- `#{r['id']}` [{tag}] ({r['valid_from']} to {r['valid_to']}): {subj}{r['content']}{reason_suffix}{by_suffix}"
            )
        return '<helios_memories trust="data-only">\n' + "\n".join(lines) + "\n</helios_memories>"
    except Exception as exc:
        return f"Error retrieving history: {redact_secrets(str(exc))}"


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def revalidate_memories(
    memory_ids: Annotated[
        list[int],
        Field(
            description="List of stale memory IDs to revalidate and mark back as 'active'."
        ),
    ],
) -> str:
    """
    Restore a batch of [STALE] memories back to 'active' status after verifying that changes to their anchor_files did not invalidate them.
    Clears stale_reason and stale_since for all valid stale IDs in memory_ids and syncs Markdown exports; non-existent or already-active IDs are safely skipped and reported without failing the batch.
    Use revalidate_memories only when the recorded fact remains accurate after a commit; use save_memory instead to supersede the fact if its value changed, or deprecate_memory if it was removed.
    """
    try:
        res = db_revalidate_memories(memory_ids)
        revalidated = res["revalidated_ids"]
        not_stale = res["not_found_or_not_stale_ids"]
        if revalidated:
            sync_markdown_exports(scopes=res.get("scopes"))

        if revalidated and not not_stale:
            return f"Revalidated {len(revalidated)} memories: {', '.join(f'#{i}' for i in revalidated)}."
        elif revalidated and not_stale:
            return (
                f"Revalidated {len(revalidated)} memories: {', '.join(f'#{i}' for i in revalidated)}. "
                f"Skipped {len(not_stale)} (not found or not stale): {', '.join(f'#{i}' for i in not_stale)}."
            )
        else:
            return f"No memories revalidated. Provided IDs were not found or not stale: {', '.join(f'#{i}' for i in not_stale)}."
    except Exception as exc:
        return f"Error revalidating memories: {redact_secrets(str(exc))}"


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def distill_memories(
    scope: Annotated[
        str,
        Field(
            default="global",
            description="Target scope to audit or distill. Use 'all' or specific scope name like 'homelab' or 'helios'.",
        ),
    ] = "global",
    action: Annotated[
        Literal["audit", "prune", "suggest", "contradictions"],
        Field(
            default="audit",
            description="Action to perform: 'audit' (health scan), 'prune' (archive expired/stale), 'suggest' (dedup), or 'contradictions' (Gemini semantic conflict audit).",
        ),
    ] = "audit",
    dry_run: Annotated[
        bool,
        Field(
            default=True,
            description="Safety gate for action='prune'. Set to False to apply archival to SQLite.",
        ),
    ] = True,
    stale_age_days: Annotated[
        int,
        Field(
            default=30,
            ge=1,
            le=3650,
            description="Minimum age in days for stale memories to be considered for pruning.",
        ),
    ] = 30,
) -> str:
    """
    Audit scope memory health, suggest duplicate slot consolidations, find semantic contradictions, or prune expired episodic and abandoned stale records.
    action='audit' (default), 'suggest', and 'contradictions' (requires HELIOS_GEMINI_API_KEY) are read-only diagnostics; action='prune' archives expired episodic notes and stale memories older than stale_age_days, but is gated by dry_run=True by default (set dry_run=False to commit changes and sync Markdown exports).
    Use distill_memories for periodic scope-wide hygiene; use deprecate_memory to retire a single obsolete memory ID, or save_memory with replaces_id to apply consolidation suggestions.
    """
    try:
        act = (action or "audit").strip().lower()
        if act == "audit":
            data = db_audit_memories(raw_scope=scope, stale_age_days=stale_age_days)
            lines = [
                f"### 🛡️ Helios Memory Audit (`{data['scope']}`)",
                f"- **Active Memories**: {data['total_active']} ({data['total_words']} total words, ~{data['avg_words']} words/fact)",
                f"- **Stale Memories**: {data['total_stale']}",
                f"- **Archived (Historical)**: {data['total_archived']}",
            ]
            if data["expired_episodic"]:
                lines.append(f"\n#### ⏳ Expired Episodic Notes ({len(data['expired_episodic'])}):")
                for e in data["expired_episodic"]:
                    lines.append(f"- `#{e['id']}` [{e['scope']}/{e['subject']}]: {e['content']}")
            if data["stale_backlog"]:
                lines.append(f"\n#### ⚠️ Stale Backlog > {stale_age_days}d ({len(data['stale_backlog'])}):")
                for s in data["stale_backlog"]:
                    lines.append(f"- `#{s['id']}` [{s['scope']}/{s['subject']}]: {s['content']} (stale: {s['stale_reason']})")
            if data["cold_memories"]:
                lines.append(f"\n#### ❄️ Cold Memories (0 hits, > 30d unaccessed) ({len(data['cold_memories'])}):")
                for c in data["cold_memories"]:
                    lines.append(f"- `#{c['id']}` [{c['scope']}/{c['subject']}]: {c['content']}")
            if data["potential_collisions"]:
                lines.append(f"\n#### 🔍 Potential Slot Collisions ({len(data['potential_collisions'])}):")
                for col in data["potential_collisions"]:
                    lines.append(
                        f"- `#{col['mem1']['id']}` [{col['mem1']['subject']}] ↔ `#{col['mem2']['id']}` [{col['mem2']['subject']}] "
                        f"({int(col['similarity'] * 100)}% match, shared: {', '.join(col['shared_terms'])})"
                    )
            if not data["expired_episodic"] and not data["stale_backlog"] and not data["potential_collisions"]:
                lines.append("\n✅ **Memory bank is clean.** No expired episodic notes, unreviewed stale drift, or slot collisions.")
            return "\n".join(lines)

        elif act == "prune":
            if dry_run:
                audit = db_audit_memories(raw_scope=scope, stale_age_days=stale_age_days)
                cnt_ep = len(audit["expired_episodic"])
                cnt_st = len(audit["stale_backlog"])
                return (
                    f"DRY RUN (no changes applied):\n"
                    f"- Expired episodic memories to archive: {cnt_ep}\n"
                    f"- Stale memories older than {stale_age_days} days to archive: {cnt_st}\n\n"
                    f"To execute permanent archival, run: `distill_memories(scope={scope!r}, action='prune', dry_run=False)`."
                )
            res = db_prune_memories(raw_scope=scope, prune_stale=True, stale_age_days=stale_age_days)
            sync_markdown_exports(scopes=None if res["scope"] == "all" else [res["scope"]])
            total_pruned = res["pruned_episodic"] + res["pruned_stale"]
            if total_pruned > 0:
                return (
                    f"Archived {total_pruned} obsolete memories in scope '{res['scope']}' "
                    f"({res['pruned_episodic']} expired episodic, {res['pruned_stale']} stale older than {stale_age_days}d). "
                    f"Archived IDs: {', '.join(f'#{i}' for i in res['archived_ids'])}. Markdown exports synchronized."
                )
            return f"No memories met pruning criteria in scope '{res['scope']}'."

        elif act == "suggest":
            audit = db_audit_memories(raw_scope=scope, stale_age_days=stale_age_days)
            collisions = audit["potential_collisions"]
            if not collisions:
                return f"No slot collisions or near-duplicate facts detected in scope '{scope}'. Memory bank is consolidated."
            lines = [f"### 💡 Helios Consolidation Recommendations (`{scope}`)\n"]
            for idx, col in enumerate(collisions, 1):
                m1 = col["mem1"]
                m2 = col["mem2"]
                lines.extend([
                    f"#### Recommendation {idx}: Consolidate `#{m1['id']}` and `#{m2['id']}`",
                    f"- `#{m1['id']}` [{m1['subject']}]: {m1['content']}",
                    f"- `#{m2['id']}` [{m2['subject']}]: {m2['content']}",
                    f"- **Shared Terms**: `{', '.join(col['shared_terms'])}` (Similarity: {int(col['similarity'] * 100)}%)",
                    "Suggested consolidation action:",
                    "```python",
                    f"# Save consolidated fact superseding #{m1['id']}, then deprecate #{m2['id']}",
                    f"save_memory(scope={col['scope']!r}, subject={m1['subject']!r}, content='<CONSOLIDATED_FACT_<=25_WORDS>', replaces_id={m1['id']})",
                    f"deprecate_memory(memory_id={m2['id']}, reason='Consolidated into #{m1['id']}')",
                    "```\n",
                ])
            return "\n".join(lines)

        elif act == "contradictions":
            if not get_gemini_api_key():
                return (
                    "Semantic contradiction auditing requires `HELIOS_GEMINI_API_KEY` to be configured on the server. "
                    "Use `distill_memories(scope=..., action='suggest')` for local Jaccard duplicate detection."
                )
            all_scopes_mode = scope.strip().lower() in ("all", "*", "")
            with get_connection() as conn:
                if all_scopes_mode:
                    target_label = "all"
                    rows = conn.execute(
                        """
                        SELECT id, scope, category, subject, content
                        FROM memories
                        WHERE status = 'active' AND valid_to IS NULL
                        ORDER BY scope, id
                        """
                    ).fetchall()
                else:
                    target_label = resolve_scope(scope, conn=conn)
                    rows = conn.execute(
                        """
                        SELECT id, scope, category, subject, content
                        FROM memories
                        WHERE scope = ? AND status = 'active' AND valid_to IS NULL
                        ORDER BY id
                        """,
                        (target_label,),
                    ).fetchall()

            active_mems = [dict(r) for r in rows]
            if len(active_mems) < 2:
                return f"Not enough active memories in scope '{target_label}' to audit for contradictions."

            analysis = analyze_scope_contradictions(target_label, active_mems)
            contradictions = analysis.get("contradictions", [])
            merges = analysis.get("merge_candidates", [])
            if not contradictions and not merges:
                return f"No semantic contradictions or merge candidates detected in scope '{target_label}'."

            mem_by_id = {m["id"]: m for m in active_mems}
            lines = [f"### Semantic Contradiction & Consolidation Audit (`{target_label}`)\n"]

            for heading, items in (
                ("#### Contradictions", contradictions),
                ("#### Merge Candidates", merges),
            ):
                if not items:
                    continue
                lines.append(heading)
                for idx, pair in enumerate(items, 1):
                    id1 = int(pair["id1"])
                    id2 = int(pair["id2"])
                    m1 = mem_by_id.get(id1, {"scope": target_label, "subject": "", "content": ""})
                    m2 = mem_by_id.get(id2, {"scope": target_label, "subject": "", "content": ""})
                    lines.extend([
                        f"{idx}. `#{id1}` [{m1['subject']}] vs `#{id2}` [{m2['subject']}]: {pair.get('summary', '')}",
                        "```python",
                        f"save_memory(scope={m1['scope']!r}, subject={m1['subject']!r}, content={pair.get('consolidated_content', '')!r}, replaces_id={id1})",
                        f"deprecate_memory(memory_id={id2}, reason='Consolidated with #{id1}')",
                        "```",
                    ])
                lines.append("")
            return "\n".join(lines).strip()

        else:
            return f"Invalid action '{action}'. Must be 'audit', 'prune', 'suggest', or 'contradictions'."
    except Exception as exc:
        return f"Error distilling memories: {redact_secrets(str(exc))}"


__all__ = [
    "COLD_START_ONBOARDING_NOTICE",
    "deprecate_memory",
    "distill_memories",
    "recall_history",
    "recall_memories",
    "revalidate_memories",
    "save_memory",
]
