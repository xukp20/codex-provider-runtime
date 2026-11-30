"""One CLI for local multi-agent messaging (inbox/mail) and provider-isolated Codex tasks."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
import uuid

from . import __version__
from .config import (
    ConfigError,
    ConfigUsageError,
    clear_state_dir,
    format_config_text,
    resolve_state_dir,
    save_state_dir,
)
from .gc import format_gc_text, run_gc
from .inbox import ConsumerBusyError, InboxUsageError, format_inbox_list_text
from .mail import (
    DEFAULT_SCOPE,
    MailUsageError,
    format_mail_check_text,
    format_mail_list_text,
    format_mail_read_md,
)
from .runtime import Runtime, RuntimeFailure
from .tasks import Tasks, TERMINAL, run_watcher, select_name
from .transport import RpcError, TransportError


class UsageFailure(RuntimeFailure):
    """Invalid semantic CLI argument combination (maps to exit code 2)."""


def parser():
    p = argparse.ArgumentParser(
        description="Local multi-agent collaboration bus (inbox/mail) and provider-isolated Codex tasks"
    )
    p.add_argument("--home")
    p.add_argument("--state-dir", help="Override persistent runtime state directory (or set CPR_STATE_DIR)")
    p.add_argument("--binary")
    p.add_argument("--app-socket")
    p.add_argument("--external", action="store_true")
    p.add_argument("--as", dest="as_agent", help="Symmetric agent identity (or set CPR_AGENT)")
    p.add_argument("--sender", help="Backward-compatible alias for --as")
    commands = p.add_subparsers(dest="command", required=True)

    def target(q):
        group = q.add_mutually_exclusive_group(required=True)
        group.add_argument("--thread")
        group.add_argument("--name")
        q.add_argument("--provider")

    def mutation(q):
        q.add_argument("--request-id")

    def config(q, context=True):
        q.add_argument("--model")
        q.add_argument("--effort", choices=["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"])
        if context:
            q.add_argument("--context-window", type=int)
            q.add_argument("--auto-compact-token-limit", type=int)

    def message(q, required=False):
        group = q.add_mutually_exclusive_group(required=required)
        group.add_argument("--message")
        group.add_argument("--message-file")
        q.add_argument("--wait", action="store_true")
        q.add_argument("--reply-to", help="Authorized destination thread ID")
        q.add_argument("--timeout", type=float, default=3600)
        q.add_argument("--consumer", help="Anchor consumer cursor to this send before delivery")

    commands.add_parser("doctor")
    server = commands.add_parser("server").add_subparsers(dest="server_command", required=True)
    for name in ["status", "ensure", "stop"]:
        q = server.add_parser(name)
        q.add_argument("--provider", required=name != "status")
        if name != "status":
            mutation(q)
    for name in ["list", "find"]:
        q = commands.add_parser(name)
        q.add_argument("--name", required=name == "find")
        q.add_argument("--provider")
        q.add_argument("--archived", action="store_true")
    for name in ["create", "fork"]:
        q = commands.add_parser(name)
        if name == "fork":
            target(q)
        else:
            q.add_argument("--provider")
        q.add_argument("--title")
        q.add_argument("--cwd")
        config(q)
        message(q)
        mutation(q)
    q = commands.add_parser("resume")
    target(q)
    config(q)
    message(q)
    mutation(q)
    q = commands.add_parser("send")
    target(q)
    config(q, context=False)
    message(q, required=True)
    q.add_argument("--mode", choices=["followup", "start", "steer", "queue"], default="followup")
    mutation(q)
    for name in ["read", "interrupt"]:
        q = commands.add_parser(name)
        target(q)
        if name == "interrupt":
            q.add_argument("--turn")
            mutation(q)
    q = commands.add_parser("wait")
    q.add_argument("--thread", action="append", default=[])
    q.add_argument("--name", action="append", default=[])
    q.add_argument("--provider")
    q.add_argument("--turn")
    q.add_argument("--inbox", action="append", default=[])
    q.add_argument("--inbox-kind", action="append", default=[])
    q.add_argument("--wake-on-marker", action="append", default=[])
    q.add_argument("--marker-match", choices=["line", "substring"], default="line")
    q.add_argument("--consumer")
    q.add_argument("--no-advance", action="store_true")
    q.add_argument("--timeout", type=float, default=3600)
    q.add_argument("--idle-timeout", type=float, default=0)

    inbox = commands.add_parser("inbox").add_subparsers(dest="inbox_command", required=True)
    ipush = inbox.add_parser("push")
    ipush.add_argument("--as", dest="sub_as", help="Agent identity (or global --as / CPR_AGENT)")
    ipush.add_argument("--channel", required=True)
    ipush.add_argument("--kind", required=True)
    ipush.add_argument("--summary", required=True)
    ipush.add_argument("--thread")
    ipush.add_argument("--phase")
    ipush.add_argument("--details-path")
    payload_group = ipush.add_mutually_exclusive_group()
    payload_group.add_argument("--payload-json")
    payload_group.add_argument("--payload-file")
    mutation(ipush)
    ilist = inbox.add_parser("list")
    ilist.add_argument("--channel", required=True)
    ilist.add_argument("--consumer")
    ilist.add_argument("--unread-only", action="store_true")
    ilist.add_argument("--kind", action="append", default=[])
    ilist.add_argument("--limit", type=int)
    ilist.add_argument("--format", choices=["json", "text"], default="json")
    iack = inbox.add_parser("ack")
    iack.add_argument("--channel", required=True)
    iack.add_argument("--consumer", required=True)
    ack_group = iack.add_mutually_exclusive_group(required=True)
    ack_group.add_argument("--seq", type=int)
    ack_group.add_argument("--latest", action="store_true")

    mail = commands.add_parser("mail").add_subparsers(dest="mail_command", required=True)
    msend = mail.add_parser("send")
    msend.add_argument("--as", dest="sub_as", help="Sender identity (or global --as / CPR_AGENT)")
    msend.add_argument("--scope", help="Logical project scope (or CPR_SCOPE, default: default)")
    msend.add_argument("--to", action="append", default=[])
    msend.add_argument("--broadcast", action="store_true")
    msend.add_argument("--new", dest="allow_new", action="store_true", help="Register unseen recipient(s) in this scope")
    msend.add_argument("--priority", choices=["normal", "blocking"], default="normal")
    msend.add_argument("--subject")
    mbody = msend.add_mutually_exclusive_group()
    mbody.add_argument("--body")
    mbody.add_argument("--body-file")
    msend.add_argument("--ref", dest="refs", action="append", default=[])
    msend.add_argument("--in-reply-to")
    msend.add_argument("--reply-all", action="store_true")
    msend.add_argument("--notify-inbox", help="Optional online inbox channel to poke after fsyncing mail")
    mutation(msend)

    mcheck = mail.add_parser("check")
    mcheck.add_argument("--as", dest="sub_as", help="Reader identity (or global --as / CPR_AGENT)")
    mcheck.add_argument("--scope", help="Logical project scope (or CPR_SCOPE, default: default)")
    mcheck.add_argument("--limit", type=int, default=20)
    mcheck.add_argument("--format", choices=["json", "text"], default="json")

    mlist = mail.add_parser("list")
    mlist.add_argument("--as", dest="sub_as", help="Reader identity (or global --as / CPR_AGENT)")
    mlist.add_argument("--scope", help="Logical project scope (or CPR_SCOPE, default: default)")
    mstate = mlist.add_mutually_exclusive_group()
    mstate.add_argument("--unread", action="store_const", const="unread", dest="mail_state")
    mstate.add_argument("--archived", action="store_const", const="archived", dest="mail_state")
    mstate.add_argument("--all", action="store_const", const="all", dest="mail_state")
    mlist.set_defaults(mail_state="unread")
    mlist.add_argument("--priority", choices=["normal", "blocking"])
    mlist.add_argument("--broadcast-only", action="store_true")
    mlist.add_argument("--limit", type=int, default=20)
    mlist.add_argument("--format", choices=["json", "text"], default="json")

    mread = mail.add_parser("read")
    mread.add_argument("--id", dest="mail_id", required=True)
    mread.add_argument("--scope", help="Logical project scope (or CPR_SCOPE, default: default)")
    mread.add_argument("--format", choices=["json", "md"], default="json")

    mack = mail.add_parser("ack")
    mack.add_argument("--as", dest="sub_as", help="Reader identity (or global --as / CPR_AGENT)")
    mack.add_argument("--scope", help="Logical project scope (or CPR_SCOPE, default: default)")
    mack_target = mack.add_mutually_exclusive_group(required=True)
    mack_target.add_argument("--id", dest="mail_id")
    mack_target.add_argument("--through", dest="through_seq", type=int)
    mack.add_argument("--broadcast-only", action="store_true")
    mack.add_argument("--note")

    gc_p = commands.add_parser("gc")
    gc_p.add_argument("--max-age-days", type=float, default=14.0)
    gc_p.add_argument("--trim-inbox-days", type=float, default=None)
    gc_p.add_argument("--dry-run", action="store_true")
    gc_p.add_argument("--format", choices=["json", "text"], default="json")

    cfg = commands.add_parser("config").add_subparsers(dest="config_command", required=True)
    cfg_show = cfg.add_parser("show")
    cfg_show.add_argument("--format", choices=["json", "text"], default="json")
    cfg_set = cfg.add_parser("set")
    cfg_set.add_argument("--state-dir", dest="config_state_dir", required=True, help="Persistent custom state directory shared across agents")
    cfg_unset = cfg.add_parser("unset")
    cfg_unset.add_argument("--state-dir", dest="unset_state_dir", action="store_true", required=True, help="Remove configured stateDir and revert to default")

    q = commands.add_parser("reply")
    target(q)
    q.add_argument("--source", required=True)
    q.add_argument("--turn", required=True)
    q.add_argument("--wait", action="store_true")
    q.add_argument("--timeout", type=float, default=3600)
    mutation(q)
    commands.add_parser("_watch", help=argparse.SUPPRESS).add_argument("path", type=Path)
    return p


def status_code(result):
    return {"failed": 3, "interrupted": 4, "timeout": 5, "waitingForInput": 6}.get(result.get("status"), 0)


def _install_meta():
    meta_path = Path(__file__).resolve().parents[2] / "BUILD_META.json"
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _resolve_actor(args) -> tuple[str | None, str | None]:
    """Return (resolved_actor, explicit_actor) with precedence: --as > --sender > CPR_AGENT."""
    explicit_values: list[str] = []
    for flag, raw in (
        ("--as", getattr(args, "as_agent", None)),
        ("--sender", getattr(args, "sender", None)),
        ("--as", getattr(args, "sub_as", None)),
    ):
        if raw is None:
            continue
        cleaned = raw.strip()
        if not cleaned:
            raise UsageFailure(f"{flag} must not be empty or whitespace")
        explicit_values.append(cleaned)
    unique = list(dict.fromkeys(explicit_values))
    if len(unique) > 1:
        raise UsageFailure(f"Conflicting agent identity flags: {', '.join(unique)}")
    explicit = unique[0] if unique else None
    env_agent = (os.environ.get("CPR_AGENT") or "").strip() or None
    return (explicit or env_agent), explicit


def _resolve_scope(args) -> str:
    raw = getattr(args, "scope", None)
    if raw is not None:
        if not raw.strip():
            raise UsageFailure("--scope must not be empty or whitespace")
        return raw
    env_scope = os.environ.get("CPR_SCOPE")
    if env_scope is not None:
        if not env_scope.strip():
            raise UsageFailure("CPR_SCOPE must not be empty or whitespace")
        return env_scope
    return DEFAULT_SCOPE


def _render_output(args, result) -> str:
    fmt = getattr(args, "format", "json")
    if fmt == "json":
        return json.dumps(result, ensure_ascii=True, indent=2)
    if args.command == "mail":
        if args.mail_command == "check":
            return format_mail_check_text(result)
        if args.mail_command == "list":
            return format_mail_list_text(result)
        if args.mail_command == "read":
            return format_mail_read_md(result)
    if args.command == "inbox" and args.inbox_command == "list":
        return format_inbox_list_text(result)
    if args.command == "gc":
        return format_gc_text(result)
    if args.command == "config" and args.config_command == "show":
        return format_config_text(result)
    return json.dumps(result, ensure_ascii=True, indent=2)


async def run(args, *, commit_callbacks=None):
    command = args.command
    if command == "_watch":
        return await run_watcher(args.path)

    if command == "config":
        if args.config_command == "set":
            return save_state_dir(args.config_state_dir)
        if args.config_command == "unset":
            return clear_state_dir()
        resolved = resolve_state_dir(home=args.home, state_dir=args.state_dir, inspect_config=True)
        return {
            "configFile": str(resolved["configFile"]),
            "configExists": resolved["configExists"],
            "configuredStateDir": resolved["configuredStateDir"],
            "effectiveStateDir": str(resolved["effectiveStateDir"]),
            "stateSource": resolved["stateSource"],
        }

    actor, explicit_actor = _resolve_actor(args)
    mutating = (
        command in {"create", "fork", "resume", "send", "reply", "interrupt"}
        or (command == "server" and args.server_command != "status")
        or (command == "inbox" and args.inbox_command == "push")
        or (command == "mail" and args.mail_command in {"send", "ack"})
    )
    if args.external and mutating and not explicit_actor:
        raise RuntimeFailure("External writes require --as or --sender attribution")
    if getattr(args, "timeout", 0) < 0:
        raise RuntimeFailure("Timeout must be nonnegative")
    if getattr(args, "idle_timeout", 0) < 0:
        raise UsageFailure("Idle timeout must be nonnegative")
    for field in ["context_window", "auto_compact_token_limit"]:
        value = getattr(args, field, None)
        if value is not None and value <= 0:
            raise RuntimeFailure("Context limits must be positive")
    body = getattr(args, "message", None)
    if getattr(args, "message_file", None):
        body = Path(args.message_file).read_text(encoding="utf-8")
    if args.external and body is not None:
        body = f"[From {explicit_actor}, an external agent, via codex-provider-runtime.]\n\n" + body
    if command in {"create", "fork", "resume"} and body is None and (args.wait or args.reply_to or args.consumer):
        raise RuntimeFailure("--wait/--reply-to/--consumer require a message")
    if command == "send" and args.mode == "queue" and (args.wait or args.reply_to):
        raise RuntimeFailure("Native queue has no turn ID yet; wait/read the resulting turn separately")

    is_multi_wait = False
    if command == "wait":
        if not args.thread and not args.name and not args.inbox:
            raise UsageFailure("Specify at least one --thread, --name, or --inbox")
        if args.inbox_kind and not args.inbox:
            raise UsageFailure("--inbox-kind requires --inbox")
        if args.no_advance and not args.consumer:
            raise UsageFailure("--no-advance requires --consumer")
        is_multi_wait = (
            (len(args.thread) + len(args.name) != 1)
            or bool(args.inbox or args.wake_on_marker or args.consumer or args.idle_timeout or args.no_advance)
        )
        if args.turn and is_multi_wait:
            raise UsageFailure(
                "--turn is only supported for single-thread wait without multi-target, inbox, marker, consumer, or idle-timeout options"
            )

    if command == "inbox":
        if args.inbox_command == "list":
            if args.unread_only and not args.consumer:
                raise UsageFailure("--unread-only requires --consumer")
            if args.limit is not None and args.limit < 0:
                raise UsageFailure("--limit must be nonnegative")
        elif args.inbox_command == "ack" and args.seq is not None and args.seq < 0:
            raise UsageFailure("--seq must be nonnegative")

    if command == "gc":
        if args.max_age_days < 0:
            raise UsageFailure("--max-age-days must be nonnegative")
        if args.trim_inbox_days is not None and args.trim_inbox_days < 0:
            raise UsageFailure("--trim-inbox-days must be nonnegative")

    needs_binary = not (
        command in {"inbox", "mail", "gc"}
        or (command == "wait" and not args.thread and not args.name)
    )
    runtime = Runtime(
        args.home,
        args.binary,
        args.app_socket,
        state_dir=getattr(args, "state_dir", None),
        require_binary=needs_binary,
    )
    tasks = Tasks(runtime)
    request_id = getattr(args, "request_id", None) or str(uuid.uuid4())
    description = {
        k: v
        for k, v in vars(args).items()
        if k not in {"request_id", "wait", "reply_to", "timeout", "consumer", "format"}
    }
    if actor is not None:
        description["actor"] = actor
    if body is not None:
        description["message"] = body

    if command == "gc":
        return run_gc(
            runtime.state,
            runtime.run,
            max_age_days=args.max_age_days,
            trim_inbox_days=args.trim_inbox_days,
            dry_run=args.dry_run,
        )

    if command == "mail":
        scope = _resolve_scope(args)
        if args.mail_command == "send":
            if not actor:
                raise UsageFailure("mail send requires an identity via --as, --sender, or CPR_AGENT")
            mail_body = args.body
            if args.body_file:
                mail_body = Path(args.body_file).read_text(encoding="utf-8")
            return await tasks.mail.send(
                scope=scope,
                sender=actor,
                to=args.to or None,
                broadcast=args.broadcast,
                allow_new=args.allow_new,
                priority=args.priority,
                subject=args.subject,
                body=mail_body,
                refs=args.refs,
                in_reply_to=args.in_reply_to,
                reply_all=args.reply_all,
                request_id=args.request_id,
                notify_inbox=args.notify_inbox,
                inbox_store=tasks.inboxes if args.notify_inbox else None,
            )
        if args.mail_command == "check":
            if not actor:
                raise UsageFailure("mail check requires a reader identity via --as, --sender, or CPR_AGENT")
            if args.limit < 0:
                raise UsageFailure("--limit must be nonnegative")
            return await tasks.mail.check(scope=scope, reader=actor, limit=args.limit)
        if args.mail_command == "list":
            if not actor:
                raise UsageFailure("mail list requires a reader identity via --as, --sender, or CPR_AGENT")
            return await tasks.mail.list_mail(
                scope=scope,
                reader=actor,
                state=args.mail_state,
                priority=args.priority,
                broadcast_only=args.broadcast_only,
                limit=args.limit,
            )
        if args.mail_command == "read":
            return tasks.mail.read_mail(scope=scope, mail_id=args.mail_id)
        if not actor:
            raise UsageFailure("mail ack requires a reader identity via --as, --sender, or CPR_AGENT")
        return await tasks.mail.ack(
            scope=scope,
            reader=actor,
            mail_id=args.mail_id,
            through_seq=args.through_seq,
            broadcast_only=args.broadcast_only,
            note=args.note,
        )

    if command == "inbox":
        if args.inbox_command == "push":
            payload = None
            if args.payload_json is not None:
                try:
                    payload = json.loads(args.payload_json)
                except json.JSONDecodeError as error:
                    raise UsageFailure(f"Invalid --payload-json: {error}") from error
            elif args.payload_file is not None:
                try:
                    payload = json.loads(Path(args.payload_file).read_text(encoding="utf-8"))
                except json.JSONDecodeError as error:
                    raise UsageFailure(f"Invalid --payload-file JSON: {error}") from error
            push_desc = {
                "command": "inbox.push",
                "channel": args.channel,
                "kind": args.kind,
                "summary": args.summary,
                "sender": actor,
                "thread": args.thread,
                "phase": args.phase,
                "detailsPath": args.details_path,
                "payload": payload,
            }
            return await tasks.mutate(
                request_id,
                push_desc,
                lambda: tasks.inboxes.push(
                    args.channel,
                    kind=args.kind,
                    summary=args.summary,
                    sender=actor,
                    thread_id=args.thread,
                    phase=args.phase,
                    details_path=args.details_path,
                    payload=payload,
                    request_id=request_id,
                ),
            )
        if args.inbox_command == "list":
            cursor_seq = None
            after_seq = 0
            if args.consumer:
                cursor_data = tasks.cursors.load(args.consumer)
                cursor_seq = int((cursor_data["inboxes"].get(args.channel) or {}).get("lastSeq") or 0)
                if args.unread_only:
                    after_seq = cursor_seq
            messages, high_seq = tasks.inboxes.read(
                args.channel, after_seq=after_seq, kinds=args.kind or None, limit=args.limit,
            )
            return {
                "channel": args.channel,
                "lastSeq": high_seq,
                "cursorSeq": cursor_seq,
                "messages": messages,
            }
        seq = tasks.inboxes.latest_seq(args.channel) if args.latest else args.seq
        return await tasks.cursors.ack_inbox(args.consumer, args.channel, seq)

    if command in {"doctor", "server"}:
        if command == "doctor" or args.server_command == "status":
            rows = await runtime.status()
            if getattr(args, "provider", None):
                rows = [r for r in rows if r["provider"] == args.provider]
            out = {
                "version": __version__,
                "home": str(runtime.home),
                "stateDirectory": str(runtime.state),
                "stateSource": runtime.state_source,
                "configFile": str(runtime.config_file),
                "binary": runtime.binary,
                "runtimeDirectory": str(runtime.run),
                "inboxChannelCount": len(tasks.inboxes.known_channels()),
                "mailScopes": tasks.mail.list_scopes(),
                "servers": rows,
            }
            meta = _install_meta()
            if meta is not None:
                out["installMeta"] = meta
            return out

        async def server_operation():
            if args.server_command == "ensure":
                return asdict(await runtime.endpoint(args.provider))
            return await runtime.stop(args.provider)

        return await tasks.mutate(request_id, description, server_operation)
    if command in {"list", "find"}:
        rows = await tasks.list(args.provider, args.archived)
        if command == "find":
            return {"thread": select_name(rows, args.name)}
        if args.name:
            rows = [r for r in rows if args.name.casefold() in (r.get("name") or "").casefold()]
        return {"threads": rows}
    if command == "wait":
        if not is_multi_wait:
            row = await tasks.resolve(args.thread[0] if args.thread else None, args.name[0] if args.name else None, args.provider)
            return await tasks.wait(row, args.turn, args.timeout)
        rows = []
        for tid in args.thread:
            rows.append(await tasks.resolve(thread=tid, provider=args.provider))
        for title in args.name:
            rows.append(await tasks.resolve(name=title, provider=args.provider))
        return await tasks.wait_multi(
            rows,
            inboxes=args.inbox,
            inbox_kinds=args.inbox_kind,
            markers=args.wake_on_marker,
            marker_mode=args.marker_match,
            consumer=args.consumer,
            no_advance=args.no_advance,
            timeout=args.timeout,
            idle_timeout=args.idle_timeout,
            commit_callbacks=commit_callbacks,
        )
    source = None
    if command == "fork":
        source = await tasks.resolve(args.thread, args.name)
    elif command != "create":
        row = await tasks.resolve(args.thread, args.name, args.provider)
    destination = await tasks.resolve(thread=args.reply_to) if getattr(args, "reply_to", None) else None
    context = {}
    for attr, field in [("context_window", "model_context_window"), ("auto_compact_token_limit", "model_auto_compact_token_limit")]:
        if getattr(args, attr, None) is not None:
            context[field] = getattr(args, attr)
    if command in {"create", "fork"}:
        result = await tasks.mutate(
            request_id,
            description,
            lambda: tasks.create(
                provider=args.provider,
                source=source,
                title=args.title,
                cwd=args.cwd,
                model=args.model,
                effort=args.effort,
                context=context,
            ),
        )
        row = {"id": result["threadId"], "modelProvider": result["provider"]}
    elif command == "resume":
        result = await tasks.mutate(
            request_id,
            description,
            lambda: tasks.resume(row, model=args.model, effort=args.effort, context=context),
        )
    elif command == "read":
        return {"thread": await tasks.read(row)}
    elif command == "interrupt":
        return await tasks.mutate(request_id, description, lambda: tasks.interrupt(row, args.turn))
    elif command == "reply":
        source = await tasks.resolve(thread=args.source)
        if args.wait:
            state = await tasks.wait(source, args.turn, args.timeout)
            if state["status"] not in TERMINAL:
                return state
        return await tasks.reply(row, source, args.turn, request_id=request_id)
    else:
        result = {}
    if body is not None:
        send_id = request_id if command == "send" else request_id + ":send"
        consumer = getattr(args, "consumer", None)
        receipt = await tasks.mutate(
            send_id,
            {
                "command": "send",
                "thread": row["id"],
                "body": body,
                "mode": getattr(args, "mode", "followup"),
                "model": args.model,
                "effort": args.effort,
            },
            lambda: tasks.send(
                row,
                body,
                mode=getattr(args, "mode", "followup"),
                model=args.model,
                effort=args.effort,
                message_id=send_id,
                consumer=consumer,
            ),
        )
        result = {**result, **receipt}
        if destination:
            result.update(tasks.launch_watcher(row, receipt["turnId"], destination, send_id, timeout=0))
        if args.wait:
            result.update(await tasks.wait(row, receipt["turnId"], args.timeout))
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    commit_callbacks = []
    try:
        result = asyncio.run(run(args, commit_callbacks=commit_callbacks))
        # ASCII JSON survives Windows legacy console encodings; JSON decoders
        # recover the original Unicode titles, messages and paths exactly.
        print(_render_output(args, result), flush=True)
        for callback in commit_callbacks:
            callback()
        return status_code(result)
    except (UsageFailure, ConsumerBusyError, MailUsageError, InboxUsageError, ConfigUsageError) as error:
        print(json.dumps({"error": str(error), "errorType": type(error).__name__}, ensure_ascii=True), file=sys.stderr)
        return 2
    except (RuntimeFailure, ConfigError, RpcError, TransportError, OSError, ValueError, TimeoutError) as error:
        print(json.dumps({"error": str(error), "errorType": type(error).__name__}, ensure_ascii=True), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(json.dumps({"error": "Client interrupted; native task may still be running. Read before resending."}), file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
