"""REST API v2 routes for Users, Teams, Escalation Policies, Schedules, On-Calls, Services, and Webhooks v3."""

from __future__ import annotations

import copy
from datetime import timedelta

from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.clock import isoformat_z
from emulators.core.provider import ProviderContext
from emulators.core.store import Record
from emulators.providers.pagerduty.common import (
    API_HOST,
    SUPPORTED_WEBHOOK_EVENTS,
    compute_oncalls,
    default_admin_user,
    escalation_policy_ref,
    find_user_by_identifier,
    get_list_param,
    html_url,
    hydrate_schedule,
    new_pd_id,
    paginate_envelope,
    parse_optional_instant,
    parse_pagination,
    raise_pd_error,
    render_wire,
    require_admin,
    require_auth,
    schedule_ref,
    service_ref,
    stable_webhook_secret,
    team_ref,
    user_ref,
)


def _strip_webhook_secret(sub: Record) -> Record:
    out = copy.deepcopy(sub)
    dm = out.get("delivery_method")
    if isinstance(dm, dict):
        dm.pop("secret", None)
    return out


def register_directory_routes(app: FastAPI, ctx: ProviderContext) -> None:
    # -- Users ----------------------------------------------------------------

    @app.get("/users")
    async def list_users(request: Request, query: str | None = None) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        team_ids = set(get_list_param(request, "team_ids"))

        users = list(ctx.store["users"].values())
        if query:
            q = query.lower()
            users = [
                u
                for u in users
                if q in str(u.get("name", "")).lower() or q in str(u.get("email", "")).lower()
            ]
        if team_ids:
            users = [u for u in users if any(t.get("id") in team_ids for t in u.get("teams") or [])]

        users.sort(key=lambda u: str(u.get("name", "")).lower())
        return paginate_envelope(
            "users",
            users,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.get("/users/me")
    async def get_current_user(request: Request) -> Record:
        auth = require_auth(request, ctx)
        if auth.user is not None:
            user = auth.user
        else:
            from_header = request.headers.get("from", "").strip()
            if from_header:
                matched = find_user_by_identifier(ctx, from_header)
                if matched is None:
                    raise raise_pd_error(
                        404,
                        "User Not Found",
                        code=2100,
                        errors=[f"User '{from_header}' not found."],
                    )
                user = matched
            else:
                user = default_admin_user(ctx)
        return {"user": render_wire(user, request, ctx)}

    @app.get("/users/{user_id}")
    async def get_user(user_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        user = ctx.store["users"].get(user_id)
        if user is None:
            raise raise_pd_error(404, "User Not Found", code=2100, errors=[f"User '{user_id}' not found."])
        return {"user": render_wire(user, request, ctx)}

    # -- Teams ----------------------------------------------------------------

    @app.get("/teams")
    async def list_teams(request: Request, query: str | None = None) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        teams = list(ctx.store["teams"].values())
        if query:
            q = query.lower()
            teams = [
                t
                for t in teams
                if q in str(t.get("name", "")).lower() or q in str(t.get("description", "")).lower()
            ]
        teams.sort(key=lambda t: str(t.get("name", "")).lower())
        return paginate_envelope(
            "teams",
            teams,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.post("/teams")
    async def create_team(request: Request, payload: Record = Body(...)) -> JSONResponse:
        auth = require_auth(request, ctx)
        require_admin(auth)
        body = payload.get("team") if isinstance(payload.get("team"), dict) else payload
        name = str(body.get("name") or "").strip()
        if not name:
            raise raise_pd_error(400, "Invalid Input Provided", errors=["'team.name' is required."])

        parent_ref = None
        raw_parent = body.get("parent")
        if isinstance(raw_parent, dict) and raw_parent.get("id"):
            parent = ctx.store["teams"].get(str(raw_parent["id"]))
            if parent is None:
                raise raise_pd_error(
                    400,
                    "Invalid Input Provided",
                    errors=[f"Parent team '{raw_parent['id']}' not found."],
                )
            parent_ref = team_ref(parent)

        tid = new_pd_id(ctx, "P", 7)
        team_rec: Record = {
            "id": tid,
            "type": "team",
            "summary": name,
            "self": f"https://{API_HOST}/teams/{tid}",
            "html_url": html_url(f"/teams/{tid}"),
            "name": name,
            "description": str(body.get("description") or ""),
            "default_role": str(body.get("default_role") or "manager"),
            "parent": parent_ref,
            "_member_ids": [],
        }
        ctx.store["teams"].put(team_rec)
        return JSONResponse({"team": render_wire(team_rec, request, ctx)}, status_code=201)

    @app.get("/teams/{team_id}")
    async def get_team(team_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        team = ctx.store["teams"].get(team_id)
        if team is None:
            raise raise_pd_error(404, "Team Not Found", code=2100, errors=[f"Team '{team_id}' not found."])
        return {"team": render_wire(team, request, ctx)}

    @app.get("/teams/{team_id}/members")
    async def list_team_members(team_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        team = ctx.store["teams"].get(team_id)
        if team is None:
            raise raise_pd_error(404, "Team Not Found", code=2100, errors=[f"Team '{team_id}' not found."])
        members: list[Record] = []
        for u in ctx.store["users"]:
            if any(t.get("id") == team_id for t in u.get("teams") or []):
                members.append({"user": user_ref(u), "role": u.get("role", "manager")})
        return paginate_envelope(
            "members",
            members,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    # -- Escalation Policies --------------------------------------------------

    @app.get("/escalation_policies")
    async def list_escalation_policies(request: Request, query: str | None = None) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        user_ids = set(get_list_param(request, "user_ids"))
        team_ids = set(get_list_param(request, "team_ids"))

        policies = list(ctx.store["escalation_policies"].values())
        if query:
            q = query.lower()
            policies = [
                p
                for p in policies
                if q in str(p.get("name", "")).lower() or q in str(p.get("description", "")).lower()
            ]
        if team_ids:
            policies = [p for p in policies if any(t.get("id") in team_ids for t in p.get("teams") or [])]
        if user_ids:
            matched: list[Record] = []
            for p in policies:
                rule_users: set[str] = set()
                for rule in p.get("escalation_rules") or []:
                    for target in rule.get("targets") or []:
                        if target.get("type") == "user_reference":
                            rule_users.add(str(target.get("id")))
                        elif target.get("type") == "schedule_reference":
                            sched = ctx.store["schedules"].get(target.get("id"))
                            if sched is not None:
                                for su in sched.get("users") or []:
                                    rule_users.add(str(su.get("id")))
                if rule_users & user_ids:
                    matched.append(p)
            policies = matched

        policies.sort(key=lambda p: str(p.get("name", "")).lower())
        return paginate_envelope(
            "escalation_policies",
            policies,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.post("/escalation_policies")
    async def create_escalation_policy(request: Request, payload: Record = Body(...)) -> JSONResponse:
        auth = require_auth(request, ctx)
        require_admin(auth)
        body = (
            payload.get("escalation_policy")
            if isinstance(payload.get("escalation_policy"), dict)
            else payload
        )
        name = str(body.get("name") or "").strip()
        if not name:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'escalation_policy.name' is required."]
            )
        raw_rules = body.get("escalation_rules")
        if not isinstance(raw_rules, list) or not raw_rules:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=["'escalation_policy.escalation_rules' must be a non-empty list."],
            )

        rules_wire: list[Record] = []
        linked_schedules: list[Record] = []
        for idx, raw_rule in enumerate(raw_rules):
            if not isinstance(raw_rule, dict):
                raise raise_pd_error(
                    400,
                    "Invalid Input Provided",
                    errors=[f"Escalation rule at index {idx} must be an object."],
                )
            delay = int(raw_rule.get("escalation_delay_in_minutes") or 30)
            if delay < 1:
                raise raise_pd_error(
                    400,
                    "Invalid Input Provided",
                    errors=["'escalation_delay_in_minutes' must be at least 1."],
                )
            raw_targets = raw_rule.get("targets")
            if not isinstance(raw_targets, list) or not raw_targets:
                raise raise_pd_error(
                    400,
                    "Invalid Input Provided",
                    errors=[f"Escalation rule {idx + 1} must specify at least one target."],
                )
            targets_wire: list[Record] = []
            for t in raw_targets:
                if not isinstance(t, dict) or not t.get("id"):
                    raise raise_pd_error(400, "Invalid Input Provided", errors=["Invalid escalation target."])
                tid = str(t["id"])
                ttype = str(t.get("type") or "")
                if ttype in ("schedule_reference", "schedule"):
                    sched = ctx.store["schedules"].get(tid)
                    if sched is None:
                        raise raise_pd_error(
                            400, "Invalid Input Provided", errors=[f"Schedule '{tid}' not found."]
                        )
                    targets_wire.append(schedule_ref(sched))
                    linked_schedules.append(sched)
                elif ttype in ("user_reference", "user"):
                    user = ctx.store["users"].get(tid)
                    if user is None:
                        raise raise_pd_error(
                            400, "Invalid Input Provided", errors=[f"User '{tid}' not found."]
                        )
                    targets_wire.append(user_ref(user))
                else:
                    raise raise_pd_error(
                        400,
                        "Invalid Input Provided",
                        errors=[
                            f"Unsupported target type '{ttype}'. Expected 'user_reference' or 'schedule_reference'."
                        ],
                    )
            rules_wire.append(
                {
                    "id": new_pd_id(ctx, "P", 7),
                    "escalation_delay_in_minutes": delay,
                    "targets": targets_wire,
                }
            )

        teams_wire: list[Record] = []
        for t in body.get("teams") or []:
            if isinstance(t, dict) and t.get("id"):
                team = ctx.store["teams"].get(str(t["id"]))
                if team is None:
                    raise raise_pd_error(
                        400, "Invalid Input Provided", errors=[f"Team '{t['id']}' not found."]
                    )
                teams_wire.append(team_ref(team))

        epid = new_pd_id(ctx, "P", 7)
        ep_rec: Record = {
            "id": epid,
            "type": "escalation_policy",
            "summary": name,
            "self": f"https://{API_HOST}/escalation_policies/{epid}",
            "html_url": html_url(f"/escalation_policies/{epid}"),
            "name": name,
            "description": str(body.get("description") or ""),
            "num_loops": int(body.get("num_loops") or 0),
            "on_call_handoff_notifications": str(
                body.get("on_call_handoff_notifications") or "if_has_services"
            ),
            "escalation_rules": rules_wire,
            "services": [],
            "teams": teams_wire,
        }
        ctx.store["escalation_policies"].put(ep_rec)

        ep_ref = escalation_policy_ref(ep_rec)
        for sched in linked_schedules:
            if not any(p["id"] == epid for p in sched["escalation_policies"]):
                sched["escalation_policies"].append(copy.deepcopy(ep_ref))

        return JSONResponse({"escalation_policy": render_wire(ep_rec, request, ctx)}, status_code=201)

    @app.get("/escalation_policies/{policy_id}")
    async def get_escalation_policy(policy_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        policy = ctx.store["escalation_policies"].get(policy_id)
        if policy is None:
            raise raise_pd_error(
                404,
                "Escalation Policy Not Found",
                code=2100,
                errors=[f"Escalation policy '{policy_id}' not found."],
            )
        return {"escalation_policy": render_wire(policy, request, ctx)}

    # -- Schedules & On-Calls -------------------------------------------------

    @app.get("/schedules")
    async def list_schedules(request: Request, query: str | None = None) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        schedules = list(ctx.store["schedules"].values())
        if query:
            q = query.lower()
            schedules = [
                s
                for s in schedules
                if q in str(s.get("name", "")).lower() or q in str(s.get("description", "")).lower()
            ]
        schedules.sort(key=lambda s: str(s.get("name", "")).lower())
        return paginate_envelope(
            "schedules",
            schedules,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.get("/schedules/{schedule_id}")
    async def get_schedule(
        schedule_id: str,
        request: Request,
        since: str | None = None,
        until: str | None = None,
        time_zone: str | None = None,
    ) -> Record:
        require_auth(request, ctx)
        sched = ctx.store["schedules"].get(schedule_id)
        if sched is None:
            raise raise_pd_error(
                404, "Schedule Not Found", code=2100, errors=[f"Schedule '{schedule_id}' not found."]
            )
        now = ctx.clock.now()
        win_start = parse_optional_instant(since, "since") or now
        win_end = parse_optional_instant(until, "until") or (win_start + timedelta(days=14))
        if win_end < win_start:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'until' must be greater than or equal to 'since'."]
            )
        hydrated = hydrate_schedule(sched, since=win_start, until=win_end)
        if time_zone:
            hydrated["time_zone"] = time_zone
        return {"schedule": render_wire(hydrated, request, ctx)}

    @app.get("/oncalls")
    async def list_oncalls(
        request: Request,
        since: str | None = None,
        until: str | None = None,
        earliest: bool = False,
    ) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        schedule_ids = get_list_param(request, "schedule_ids")
        policy_ids = get_list_param(request, "escalation_policy_ids")
        user_ids = get_list_param(request, "user_ids")

        now = ctx.clock.now()
        win_start = parse_optional_instant(since, "since") or now
        win_end = parse_optional_instant(until, "until") or (win_start if since else now)
        if win_end < win_start:
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'until' must be greater than or equal to 'since'."]
            )

        oncalls = compute_oncalls(
            ctx,
            since=win_start,
            until=win_end,
            schedule_ids=schedule_ids or None,
            escalation_policy_ids=policy_ids or None,
            user_ids=user_ids or None,
            earliest=earliest,
        )
        return paginate_envelope(
            "oncalls",
            oncalls,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    # -- Services -------------------------------------------------------------

    @app.get("/services")
    async def list_services(request: Request, query: str | None = None) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        team_ids = set(get_list_param(request, "team_ids"))

        services = list(ctx.store["services"].values())
        if query:
            q = query.lower()
            services = [
                s
                for s in services
                if q in str(s.get("name", "")).lower() or q in str(s.get("description", "")).lower()
            ]
        if team_ids:
            services = [s for s in services if any(t.get("id") in team_ids for t in s.get("teams") or [])]

        services.sort(key=lambda s: str(s.get("name", "")).lower())
        return paginate_envelope(
            "services",
            services,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.post("/services")
    async def create_service(request: Request, payload: Record = Body(...)) -> JSONResponse:
        auth = require_auth(request, ctx)
        require_admin(auth)
        body = payload.get("service") if isinstance(payload.get("service"), dict) else payload
        name = str(body.get("name") or "").strip()
        if not name:
            raise raise_pd_error(400, "Invalid Input Provided", errors=["'service.name' is required."])

        ep_input = body.get("escalation_policy")
        if not isinstance(ep_input, dict) or not ep_input.get("id"):
            raise raise_pd_error(
                400, "Invalid Input Provided", errors=["'service.escalation_policy.id' is required."]
            )
        ep_rec = ctx.store["escalation_policies"].get(str(ep_input["id"]))
        if ep_rec is None:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=[f"Escalation policy '{ep_input['id']}' not found."],
            )

        now_iso = isoformat_z(ctx.clock.now())
        svc_id = new_pd_id(ctx, "P", 7)
        int_id = new_pd_id(ctx, "P", 7)
        routing_key = str(body.get("integration_key") or body.get("routing_key") or f"rk_{ctx.ids.hex(16)}")

        teams_wire = copy.deepcopy(ep_rec.get("teams") or [])
        if isinstance(body.get("teams"), list):
            teams_wire = []
            for t in body["teams"]:
                if isinstance(t, dict) and t.get("id"):
                    team = ctx.store["teams"].get(str(t["id"]))
                    if team is None:
                        raise raise_pd_error(
                            400, "Invalid Input Provided", errors=[f"Team '{t['id']}' not found."]
                        )
                    teams_wire.append(team_ref(team))

        integration_rec: Record = {
            "id": int_id,
            "type": "events_api_v2_inbound_integration",
            "summary": "Events API v2",
            "self": f"https://{API_HOST}/services/{svc_id}/integrations/{int_id}",
            "html_url": html_url(f"/services/{svc_id}/integrations/{int_id}"),
            "name": "Events API v2",
            "integration_key": routing_key,
            "vendor": None,
        }

        svc_rec: Record = {
            "id": svc_id,
            "type": "service",
            "summary": name,
            "self": f"https://{API_HOST}/services/{svc_id}",
            "html_url": html_url(f"/services/{svc_id}"),
            "name": name,
            "description": str(body.get("description") or ""),
            "status": str(body.get("status") or "active"),
            "auto_resolve_timeout": body.get("auto_resolve_timeout", 14400),
            "acknowledgement_timeout": body.get("acknowledgement_timeout", 1800),
            "created_at": now_iso,
            "updated_at": now_iso,
            "alert_creation": str(body.get("alert_creation") or "create_alerts_and_incidents"),
            "escalation_policy": escalation_policy_ref(ep_rec),
            "teams": teams_wire,
            "integrations": [integration_rec],
        }
        ctx.store["services"].put(svc_rec)
        ep_rec["services"].append(service_ref(svc_rec))
        return JSONResponse({"service": render_wire(svc_rec, request, ctx)}, status_code=201)

    @app.get("/services/{service_id}")
    async def get_service(service_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        svc = ctx.store["services"].get(service_id)
        if svc is None:
            raise raise_pd_error(
                404, "Service Not Found", code=2100, errors=[f"Service '{service_id}' not found."]
            )
        return {"service": render_wire(svc, request, ctx)}

    @app.put("/services/{service_id}")
    async def update_service(service_id: str, request: Request, payload: Record = Body(...)) -> Record:
        auth = require_auth(request, ctx)
        require_admin(auth)
        svc = ctx.store["services"].get(service_id)
        if svc is None:
            raise raise_pd_error(
                404, "Service Not Found", code=2100, errors=[f"Service '{service_id}' not found."]
            )
        body = payload.get("service") if isinstance(payload.get("service"), dict) else payload

        if body.get("name"):
            svc["name"] = str(body["name"]).strip()
            svc["summary"] = svc["name"]
        if "description" in body and body["description"] is not None:
            svc["description"] = str(body["description"])
        if "status" in body and body["status"] is not None:
            status = str(body["status"])
            if status not in ("active", "warning", "critical", "maintenance", "disabled"):
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=[f"Invalid service status '{status}'."]
                )
            svc["status"] = status
        if "auto_resolve_timeout" in body:
            svc["auto_resolve_timeout"] = body["auto_resolve_timeout"]
        if "acknowledgement_timeout" in body:
            svc["acknowledgement_timeout"] = body["acknowledgement_timeout"]
        if body.get("alert_creation"):
            svc["alert_creation"] = str(body["alert_creation"])
        if "escalation_policy" in body and isinstance(body["escalation_policy"], dict):
            ep_id = str(body["escalation_policy"].get("id") or "")
            new_ep = ctx.store["escalation_policies"].get(ep_id)
            if new_ep is None:
                raise raise_pd_error(
                    400, "Invalid Input Provided", errors=[f"Escalation policy '{ep_id}' not found."]
                )
            old_ep_id = (svc.get("escalation_policy") or {}).get("id")
            if old_ep_id and old_ep_id != ep_id:
                old_ep = ctx.store["escalation_policies"].get(old_ep_id)
                if old_ep is not None:
                    old_ep["services"] = [s for s in old_ep["services"] if s["id"] != service_id]
            svc["escalation_policy"] = escalation_policy_ref(new_ep)
            if not any(s["id"] == service_id for s in new_ep["services"]):
                new_ep["services"].append(service_ref(svc))

        svc["updated_at"] = isoformat_z(ctx.clock.now())
        return {"service": render_wire(svc, request, ctx)}

    # -- Webhooks v3 ----------------------------------------------------------

    @app.get("/webhook_subscriptions")
    async def list_webhook_subscriptions(request: Request) -> Record:
        require_auth(request, ctx)
        limit, offset, include_total = parse_pagination(request)
        subs = [_strip_webhook_secret(s) for s in ctx.store["webhook_subscriptions"].values()]
        return paginate_envelope(
            "webhook_subscriptions",
            subs,
            limit=limit,
            offset=offset,
            include_total=include_total,
            request=request,
            ctx=ctx,
        )

    @app.post("/webhook_subscriptions")
    async def create_webhook_subscription(request: Request, payload: Record = Body(...)) -> JSONResponse:
        auth = require_auth(request, ctx)
        require_admin(auth)
        body = (
            payload.get("webhook_subscription")
            if isinstance(payload.get("webhook_subscription"), dict)
            else payload
        )

        dm = body.get("delivery_method")
        if not isinstance(dm, dict) or not dm.get("url"):
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=["'webhook_subscription.delivery_method.url' is required."],
            )
        events = body.get("events")
        if not isinstance(events, list) or not events:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=["'webhook_subscription.events' must be a non-empty list."],
            )
        invalid_events = [e for e in events if e not in SUPPORTED_WEBHOOK_EVENTS]
        if invalid_events:
            raise raise_pd_error(
                400,
                "Invalid Input Provided",
                errors=[f"Unsupported webhook event(s): {', '.join(str(e) for e in invalid_events)}."],
            )

        sub_id = new_pd_id(ctx, "P", 7)
        secret = str(dm.get("secret") or stable_webhook_secret(sub_id, dm["url"]))
        raw_filter = body.get("filter")
        if isinstance(raw_filter, dict) and raw_filter.get("type"):
            sub_filter: Record = {"type": str(raw_filter["type"])}
            if raw_filter.get("id"):
                sub_filter["id"] = str(raw_filter["id"])
        else:
            sub_filter = {"type": "account_reference"}

        custom_headers: list[Record] = []
        for ch in dm.get("custom_headers") or []:
            if isinstance(ch, dict) and ch.get("name"):
                custom_headers.append({"name": str(ch["name"]), "value": str(ch.get("value", ""))})

        sub_rec: Record = {
            "id": sub_id,
            "type": "webhook_subscription",
            "active": bool(body.get("active", True)),
            "description": str(body.get("description") or ""),
            "events": [str(e) for e in events],
            "filter": sub_filter,
            "delivery_method": {
                "id": new_pd_id(ctx, "P", 7),
                "type": str(dm.get("type") or "http_delivery_method"),
                "url": str(dm["url"]),
                "custom_headers": custom_headers,
                "secret": secret,
                "temporarily_disabled": False,
            },
            "self": f"https://{API_HOST}/webhook_subscriptions/{sub_id}",
            "_secret": secret,
        }
        ctx.store["webhook_subscriptions"].put(sub_rec)
        # Real PagerDuty returns delivery_method.secret on POST creation only.
        return JSONResponse({"webhook_subscription": render_wire(sub_rec, request, ctx)}, status_code=201)

    @app.get("/webhook_subscriptions/{sub_id}")
    async def get_webhook_subscription(sub_id: str, request: Request) -> Record:
        require_auth(request, ctx)
        sub = ctx.store["webhook_subscriptions"].get(sub_id)
        if sub is None:
            raise raise_pd_error(
                404,
                "Webhook Subscription Not Found",
                code=2100,
                errors=[f"Webhook subscription '{sub_id}' not found."],
            )
        return {"webhook_subscription": render_wire(_strip_webhook_secret(sub), request, ctx)}

    @app.delete("/webhook_subscriptions/{sub_id}")
    async def delete_webhook_subscription(sub_id: str, request: Request) -> Response:
        auth = require_auth(request, ctx)
        require_admin(auth)
        deleted = ctx.store["webhook_subscriptions"].delete(sub_id)
        if deleted is None:
            raise raise_pd_error(
                404,
                "Webhook Subscription Not Found",
                code=2100,
                errors=[f"Webhook subscription '{sub_id}' not found."],
            )
        return Response(status_code=204)
