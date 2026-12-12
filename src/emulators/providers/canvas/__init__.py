"""Canvas LMS courses and gradebook for Halcyon's internal training."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.errors import EmulatorError
from emulators.core.provider import Provider, ProviderContext, external_base
from emulators.core.store import Record

from .auth import current, error, install

COURSES = "/api/v1/courses"
ASSIGNMENTS = COURSES + "/{course_id}/assignments"
SUBMISSIONS = ASSIGNMENTS + "/{assignment_id}/submissions"


def page(request: Request, rows: list[Record]) -> JSONResponse:
    q = request.query_params
    try:
        number = max(1, int(q.get("page", "1")))
        size = max(1, min(100, int(q.get("per_page", "10"))))
    except ValueError as exc:
        raise error(400, "Invalid pagination parameters.") from exc
    last = max(1, math.ceil(len(rows) / size))
    links = {"current": number, "first": 1, "last": last}
    if number < last:
        links["next"] = number + 1
    if number > 1:
        links["prev"] = number - 1
    base = external_base(request) + request.url.path.removeprefix(request.scope.get("root_path", ""))
    keep = [(k, v) for k, v in q.multi_items() if k not in {"access_token", "page", "per_page"}]
    header = []
    for rel, n in links.items():
        params = urlencode([*keep, ("page", n), ("per_page", size)])
        header.append(f'<{base}?{params}>; rel="{rel}"')
    return JSONResponse(rows[(number - 1) * size : number * size], headers={"Link": ", ".join(header)})


async def payload(request: Request, key: str) -> Record:
    """Support both Rails bracket notation and the corresponding JSON body."""
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            data = await request.json()
        except ValueError as exc:
            raise error(400, "Invalid JSON.") from exc
        if isinstance(data, dict) and isinstance(data.get(key), dict):
            return data[key]
        raise error(400, f"Missing {key}.")
    form = await request.form()
    result = {}
    for name in form:
        if name.startswith(key + "["):
            field = name[len(key) + 1 :].split("]")[0]
            result[field] = form.getlist(name) if name.endswith("[]") else form[name]
    return result


def numeric(value: Any) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise error(400, "Invalid score.") from exc
    if not math.isfinite(result):
        raise error(400, "Invalid score.")
    return result


def save_assignment(
    ctx: ProviderContext, course_id: int, fields: Record, when: datetime, previous: Record | None = None
) -> Record:
    """An edit must preserve existing attempts and assigned grades."""
    if previous:
        fields = {**previous, **fields}
    name = fields.get("name")
    if not isinstance(name, str) or not name.strip():
        raise error(400, "Name is required.")
    types = fields.get("submission_types", ["none"])
    if types not in (["none"], ["online_text_entry"]):
        raise error(400, "Invalid submission types.")
    try:
        due = isoformat_z(parse_instant(str(fields["due_at"]))) if fields.get("due_at") else None
    except ValueError as exc:
        raise error(400, "Invalid due date.") from exc
    points = numeric(fields.get("points_possible", 0))
    if points < 0:
        raise error(400, "Invalid points possible.")
    published = str(fields.get("published", False)).lower() in ("true", "1")
    if (
        previous
        and previous["has_submitted_submissions"]
        and (not published or types != previous["submission_types"])
    ):
        raise error(400, "This assignment already has submissions.")
    aid = previous["id"] if previous else ctx.ids.sequence("assignment", 1001)
    assignment = ctx.store["assignments"].put(
        {
            "id": aid,
            "course_id": course_id,
            "name": name,
            "description": fields.get("description"),
            "points_possible": points,
            "grading_type": "points",
            "due_at": due,
            "submission_types": types,
            "created_at": previous["created_at"] if previous else isoformat_z(when),
            "updated_at": isoformat_z(when),
            "published": published,
            "has_submitted_submissions": bool(previous and previous["has_submitted_submissions"]),
        }
    )
    if previous:
        for row in ctx.store["submissions"].where(assignment_id=aid):
            row["late"] = bool(due and row["submitted_at"] and row["submitted_at"] > due)
        return assignment
    for row in ctx.store["enrollments"].where(course_id=course_id, type="StudentEnrollment"):
        ctx.store["submissions"].put(
            {
                "id": ctx.ids.sequence("submission", 10001),
                "assignment_id": aid,
                "user_id": row["user_id"],
                "workflow_state": "unsubmitted",
                "attempt": None,
                "grade": None,
                "score": None,
                "body": None,
                "submission_type": None,
                "submitted_at": None,
                "graded_at": None,
                "grader_id": None,
                "late": False,
                "grade_matches_current_submission": True,
            }
        )
    return assignment


class Canvas(Provider):
    name = "canvas"
    title = "Canvas LMS"
    hosts = ("*.instructure.com",)
    default_port = 44135
    description = "Internal training courses, rosters, assignments, text submissions and grading."
    credentials = {"teacher": "p001", "student": "p018", "client_id": "1234", "client_secret": "canvas-test"}

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {"errors": [{"message": message}]}

    def seed(self, ctx: ProviderContext) -> None:
        for person in ctx.world.active_employees:
            ctx.store["users"].put(
                {
                    "id": int(person.id[1:]),
                    "name": person.display_name,
                    "sortable_name": f"{person.last_name}, {person.first_name}",
                    "short_name": person.first_name,
                    "login_id": person.email,
                }
            )
        for dept in ctx.world.departments:
            cid = ctx.ids.sequence("course", 101)
            ctx.store["courses"].put(
                {
                    "id": cid,
                    "name": f"{dept.name} foundations",
                    "course_code": f"{dept.id.upper()}-101",
                    "workflow_state": "available",
                    "account_id": 1,
                    "root_account_id": 1,
                    "enrollment_term_id": 1,
                    "created_at": isoformat_z(ctx.world.anchor),
                    "is_public": False,
                }
            )
            for person in ctx.world.active_employees:
                if dept.id != "exec" and person.department_id != dept.id:
                    continue
                role = "TeacherEnrollment" if person.id == dept.head_id else "StudentEnrollment"
                ctx.store["enrollments"].put(
                    {
                        "id": ctx.ids.sequence("enrollment"),
                        "course_id": cid,
                        "user_id": int(person.id[1:]),
                        "type": role,
                        "role": role,
                        "enrollment_state": "active",
                    }
                )
            for title in ("Case analysis", "Reflection"):
                save_assignment(
                    ctx,
                    cid,
                    {
                        "name": f"{dept.name} - {title}",
                        "description": dept.description,
                        "published": True,
                        "submission_types": ["online_text_entry"],
                        "points_possible": 20,
                    },
                    ctx.world.anchor,
                )

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        install(app, ctx)

        def enrollment(request: Request, course_id: int, *, teacher: bool = False) -> Record:
            actor = current(ctx, request)
            if not ctx.store["courses"].get(str(course_id)):
                raise error(404, "The specified resource does not exist.")
            row = ctx.store["enrollments"].first(course_id=course_id, user_id=actor["id"])
            if not row or (teacher and row["type"] != "TeacherEnrollment"):
                raise error(401, "user not authorized to perform that action")
            return row

        def course(row: Record) -> Record:
            info = ctx.store["courses"].get(str(row["course_id"]))
            brief = {
                "user_id": row["user_id"],
                "type": row["type"].removesuffix("Enrollment").lower(),
                "role": row["role"],
                "enrollment_state": "active",
            }
            return {**info, "enrollments": [brief]}

        def assignment(request: Request, member: Record, aid: int) -> Record:
            obj = ctx.store["assignments"].first(id=aid, course_id=member["course_id"])
            if not obj or (not obj["published"] and member["type"] == "StudentEnrollment"):
                raise error(404, "The specified resource does not exist.")
            url = f"{external_base(request)}/courses/{member['course_id']}/assignments/{aid}"
            return {**obj, "html_url": url}

        def submission(member: Record, aid: int, user_id: str) -> Record:
            if user_id == "self":
                user_id = str(member["user_id"])
            if member["type"] == "StudentEnrollment" and user_id != str(member["user_id"]):
                raise error(401, "user not authorized to perform that action")
            row = (
                ctx.store["submissions"].first(assignment_id=aid, user_id=int(user_id))
                if user_id.isascii() and user_id.isdigit() and len(user_id) < 20
                else None
            )
            if not row:
                raise error(404, "The specified resource does not exist.")
            return row

        @app.get("/api/v1/users/self")
        @app.get("/api/v1/users/self/profile")
        async def me(request: Request) -> Record:
            return current(ctx, request)

        @app.get(COURSES)
        async def courses(request: Request) -> Response:
            actor = current(ctx, request)
            rows = ctx.store["enrollments"].where(user_id=actor["id"])
            kind = request.query_params.get("enrollment_type")
            return page(
                request, [course(e) for e in rows if not kind or e["type"] == kind.title() + "Enrollment"]
            )

        @app.get(COURSES + "/{id}")
        async def show_course(request: Request, id: int) -> Record:
            return course(enrollment(request, id))

        @app.get(COURSES + "/{course_id}/users")
        async def roster(request: Request, course_id: int) -> Response:
            enrollment(request, course_id, teacher=True)
            rows = ctx.store["enrollments"].where(course_id=course_id)
            kinds = request.query_params.getlist("enrollment_type[]")
            return page(
                request,
                [
                    ctx.store["users"].get(str(r["user_id"]))
                    for r in rows
                    if not kinds or r["type"].removesuffix("Enrollment").lower() in kinds
                ],
            )

        @app.get(ASSIGNMENTS)
        async def assignments(request: Request, course_id: int) -> Response:
            member = enrollment(request, course_id)
            search = request.query_params.get("search_term", "").casefold()
            drafts = member["type"] == "TeacherEnrollment" and request.query_params.get("published") != "true"
            return page(
                request,
                [
                    assignment(request, member, a["id"])
                    for a in ctx.store["assignments"].where(course_id=course_id)
                    if (drafts or a["published"]) and search in a["name"].casefold()
                ],
            )

        @app.get(ASSIGNMENTS + "/{id}")
        async def show_assignment(request: Request, course_id: int, id: int) -> Record:
            return assignment(request, enrollment(request, course_id), id)

        @app.post(ASSIGNMENTS, status_code=201)
        async def create_assignment(request: Request, course_id: int) -> Record:
            teacher = enrollment(request, course_id, teacher=True)
            obj = save_assignment(ctx, course_id, await payload(request, "assignment"), ctx.clock.now())
            return assignment(request, teacher, obj["id"])

        @app.put(ASSIGNMENTS + "/{id}")
        async def edit_assignment(request: Request, course_id: int, id: int) -> Record:
            teacher = enrollment(request, course_id, teacher=True)
            changes = await payload(request, "assignment")
            previous = assignment(request, teacher, id)
            save_assignment(ctx, course_id, changes, ctx.clock.now(), previous)
            return assignment(request, teacher, id)

        @app.get(SUBMISSIONS)
        async def submissions(request: Request, course_id: int, assignment_id: int) -> Response:
            teacher = enrollment(request, course_id, teacher=True)
            assignment(request, teacher, assignment_id)
            rows = ctx.store["submissions"].where(assignment_id=assignment_id)
            state = request.query_params.get("workflow_state")
            return page(request, [r for r in rows if not state or r["workflow_state"] == state])

        @app.get(SUBMISSIONS + "/{user_id}")
        async def show_submission(
            request: Request, course_id: int, assignment_id: int, user_id: str
        ) -> Record:
            member = enrollment(request, course_id)
            assignment(request, member, assignment_id)
            return submission(member, assignment_id, user_id)

        @app.post(SUBMISSIONS, status_code=201)
        async def submit(request: Request, course_id: int, assignment_id: int, response: Response) -> Record:
            member = enrollment(request, course_id)
            obj = assignment(request, member, assignment_id)
            if member["type"] != "StudentEnrollment":
                raise error(401, "user not authorized to perform that action")
            data = await payload(request, "submission")
            if (
                data.get("submission_type") != "online_text_entry"
                or "online_text_entry" not in obj["submission_types"]
            ):
                raise EmulatorError(400, {"message": "Invalid submission[submission_type] given"})
            if not isinstance(data.get("body"), str) or not data["body"].strip():
                raise EmulatorError(
                    400,
                    {
                        "message": (
                            "Invalid parameters for submission_type online_text_entry. "
                            "Required: submission[body]"
                        )
                    },
                )
            row = submission(member, assignment_id, "self")
            now = ctx.clock.now()
            row.update(
                submission_type=data["submission_type"],
                body=data["body"],
                submitted_at=isoformat_z(now),
                attempt=(row["attempt"] or 0) + 1,
                workflow_state="submitted",
                grade_matches_current_submission=row["grade"] is None,
                late=bool(obj["due_at"] and now > parse_instant(obj["due_at"])),
            )
            ctx.store["assignments"].update(str(assignment_id), has_submitted_submissions=True)
            response.headers["Location"] = (
                f"{external_base(request)}/api/v1/courses/{course_id}/assignments/{assignment_id}"
                f"/submissions/{row['user_id']}"
            )
            return row

        @app.put(SUBMISSIONS + "/{user_id}")
        async def grade(request: Request, course_id: int, assignment_id: int, user_id: str) -> Record:
            teacher = enrollment(request, course_id, teacher=True)
            obj = assignment(request, teacher, assignment_id)
            row = submission(teacher, assignment_id, user_id)
            value = str((await payload(request, "submission")).get("posted_grade", "")).strip()
            score = numeric(value.removesuffix("%"))
            if value.endswith("%"):
                score = numeric(score / 100 * obj["points_possible"])
            row.update(
                workflow_state="graded",
                score=score,
                grade=f"{score:g}",
                grader_id=teacher["user_id"],
                graded_at=isoformat_z(ctx.clock.now()),
                grade_matches_current_submission=True,
            )
            return row


PROVIDER = Canvas()
