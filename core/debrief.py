from core import stats_registry, turn_cards
import asyncio
from typing import Any, Dict, List
from core.logging_utils import log_debug, log_info, log_warning
from core.config_manager import config_registry

# Expose config flag
try:
    from core.variables_engine import register_exposed_var

    register_exposed_var(
        "ENABLE_DEBRIEF",
        label="Enable Debrief (postflight)",
        default=True,
        value_type=bool,
        ui_type="bool",
        description="Enable Debrief postflight hooks from plugins",
        scope="agent",
        component="debrief",
        needs_component_reload=False,
    )
    register_exposed_var(
        "AUTO_RECOVERY_POLICY",
        label="Auto Recovery Policy",
        default="require_review",
        value_type=str,
        ui_type="select",
        description=(
            "Policy for debrief recovery actions: require_review | auto_under_policy | auto_always"
        ),
        scope="agent",
        component="debrief",
        needs_component_reload=False,
        advanced=True,
        options=["require_review", "auto_under_policy", "auto_always"],
    )
    register_exposed_var(
        "AUTO_RECOVERY_TIME_WINDOW",
        label="Auto Recovery Time Window (s)",
        default=86400,
        value_type=int,
        ui_type="number",
        description="How far back Debrief should consider unresolved promises for recovery actions",
        scope="agent",
        component="debrief",
        needs_component_reload=False,
        advanced=True,
    )
except Exception:
    pass


@turn_cards.timed("debrief")
@stats_registry.with_purpose("debrief")
async def run_debrief(
    processed_actions: List[Dict],
    failed_actions: List[Dict],
    results: Dict,
    context: dict[str, Any] | None = None,
    original_message: Any = None,
) -> None:
    enabled = bool(config_registry.get_var("ENABLE_DEBRIEF", True))
    # log entry and received data
    log_debug(
        f"[debrief] run_debrief start: enabled={enabled} processed={processed_actions!r} failed={failed_actions!r} results={results!r} context={context!r} original_message={original_message!r}"
    )
    if not enabled:
        log_debug("[debrief] ENABLE_DEBRIEF disabled, skipping debrief hooks")
        return

    try:
        from core.core_initializer import PLUGIN_REGISTRY

        plugins = list(PLUGIN_REGISTRY.values())
    except Exception as e:
        log_warning(f"[debrief] Failed to access PLUGIN_REGISTRY: {e}")
        plugins = []

    recovery_actions: List[Dict[str, Any]] = []
    log_debug("[debrief] beginning plugin on_debrief loop")

    for plugin in plugins:
        try:
            if hasattr(plugin, "on_debrief"):
                log_debug(
                    f"[debrief] calling plugin {plugin.__class__.__name__}.on_debrief"
                )
                try:
                    rval = plugin.on_debrief(
                        processed_actions=processed_actions,
                        failed_actions=failed_actions,
                        results=results,
                        context=context or {},
                        original_message=original_message,
                    )
                except TypeError:
                    rval = plugin.on_debrief(
                        processed_actions,
                        failed_actions,
                        results,
                        context or {},
                        original_message,
                    )
                if asyncio.iscoroutine(rval):
                    await rval
                log_debug(
                    f"[debrief] plugin {plugin.__class__.__name__} returned {rval!r}"
                )
                if isinstance(rval, dict) and rval.get("recovery_actions"):
                    actions = rval.get("recovery_actions")
                    if isinstance(actions, list):
                        recovery_actions.extend(actions)
        except Exception as e:
            log_warning(
                f"[debrief] Plugin {plugin.__class__.__name__} on_debrief failed: {e}"
            )

    # Extension post-turn hook (debrief.contribute): the same moment for
    # extensions that ran as plugins before.  Bounded and fail-soft inside.
    try:
        from core.extensions.debrief_hooks import notify_debrief

        await notify_debrief(
            processed_actions, failed_actions, results, context, original_message
        )
    except Exception as e:
        log_warning(f"[debrief] Extension debrief hook failed: {type(e).__name__}")

    if recovery_actions:
        log_debug(f"[debrief] collected recovery_actions: {recovery_actions!r}")
        policy = str(
            config_registry.get_value(
                "AUTO_RECOVERY_POLICY", "require_review", value_type=str
            )
            or "require_review"
        ).lower()

        if policy in ("auto_always", "auto_under_policy"):
            try:
                from core.action_parser import run_actions
                from core.action_safety import is_action_allowed_for_execution

                to_execute = []
                for item in recovery_actions:
                    if not isinstance(item, dict):
                        continue
                    action_type = item.get("action_type") or item.get("type")
                    payload = item.get("payload") or {}
                    if not action_type:
                        continue
                    action = {"type": action_type, "payload": payload}

                    if policy == "auto_under_policy":
                        allowed, reason, _ = is_action_allowed_for_execution(
                            action, context or {}, original_message
                        )
                        if not allowed:
                            log_info(
                                f"[debrief] Recovery action blocked by policy: {action_type} ({reason})"
                            )
                            continue

                    to_execute.append(action)

                if to_execute:
                    run_context = dict(context or {})
                    run_context["from_debrief"] = True
                    run_context["debrief_ran"] = True
                    run_context["debrief_depth"] = (
                        int(run_context.get("debrief_depth", 0) or 0) + 1
                    )
                    run_context["recovery_actions"] = recovery_actions

                    if original_message is not None:
                        chat_id = getattr(original_message, "chat_id", None)
                        thread_id = getattr(original_message, "thread_id", None)
                        interface_path = getattr(
                            original_message, "interface_path", None
                        )

                        if chat_id is not None and "chat_id" not in run_context:
                            run_context["chat_id"] = chat_id
                        if thread_id is not None and "thread_id" not in run_context:
                            run_context["thread_id"] = thread_id
                        if interface_path and "interface_path" not in run_context:
                            run_context["interface_path"] = interface_path

                    log_info(
                        f"[debrief] Executing {len(to_execute)} recovery action(s) (policy={policy})"
                    )
                    await run_actions(to_execute, run_context, None, original_message)
            except Exception as e:
                log_warning(f"[debrief] Recovery execution failed: {e}")
        else:
            # Require review: stash in context and notify for visibility
            try:
                if isinstance(context, dict):
                    context["recovery_actions"] = recovery_actions
            except Exception:
                pass
            try:
                from core.notifier import notify_intelligent

                notify_intelligent(
                    f"Debrief detected {len(recovery_actions)} recovery action(s) requiring review."
                )
            except Exception:
                pass

    log_debug(f"[debrief] final context after debrief: {context!r}")
    log_info("[debrief] Debrief hooks completed")
