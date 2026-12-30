"""Web API: projects, material catalogue and workbook checks."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import (
    actions3d,
    adsec,
    atomic,
    changes,
    checker,
    clash_report,
    clock,
    deformed,
    drawings,
    durability,
    dxf,
    existing,
    fresh,
    furniture_report,
    governing3d,
    matrix,
    method,
    package,
    pdfsheets,
    revit,
    sequence,
    sheets,
    site3d,
    trials,
    views,
)
from . import errors as errors_mod
from . import films as films_mod
from . import furniture as furniture_mod
from . import moved as moved_piles
from . import runner as runner_mod
from .alignment import part_designs, plan_geometry, wall_lines
from .clashes import Clashes, _clean, apply_connections, assumptions, find_clashes
from .costing import cost_project
from .design import standard as standard_mod
from .design import stop as stop_mod
from .design.deflection import estimate as estimate_deflections
from .design.export import pile_cages
from .design.governing import workbook as governing_workbook
from .design.runner import along_axis, factored_elements, run_section, section_alignment
from .design.spw import workbook as spw_workbook
from .design.stop import Stopped
from .elements import CombinationType, ElementType, combination_type
from .geometry import section_geometry
from .importer import is_header
from .joints import joints_drawing, section_joints
from .materials import catalogue
from .project import (
    ClashSettings,
    CombiWallInput,
    DesignSettings,
    ElementCheck,
    PileInput,
    Project,
    ProjectInfo,
    Section,
    SheetPileInput,
    Site,
    SlabInput,
    WeldSettings,
    WhatIf,
    _now,
    with_project_grades,
)
from .reader import UnsupportedWorkbook
from .report import (
    RENDERERS,
    build_matrix_report,
    build_report,
    build_scenarios_report,
    build_trials_report,
)
from .review import choices
from .stepped import assemble, is_read, read_step
from .store import UPLOAD_ID, ProjectNotFound, ProjectStore, housekeeping
from .suggest import suggest
from .validation import (
    MERGE_MODES,
    ImportResult,
    apply_mapping,
    apply_section,
    combination_check,
    drop_sheets,
    edit_sheet,
    import_workbook,
    merge_workbooks,
)

STATIC = Path(__file__).parent / "static"
ALLOWED = {".xlsb", ".xlsx", ".xlsm"}

app = FastAPI(title="Triton")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.include_router(films_mod.router)


def store() -> ProjectStore:
    # Created per request so TRITON_DATA_DIR can change between tests.
    return ProjectStore()


@app.get("/")
def index() -> HTMLResponse:
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    # A new version of a file gets a new address, so no browser keeps running an old one.
    for name in ("app.js", "style.css", "projects.css", "cdt/cdt.css"):
        page = page.replace(f'static/{name}"', f'static/{name}?v={int((STATIC / name).stat().st_mtime)}"')
    # The modules app.js imports get new addresses too, through an import map.
    # The CDT SDK's web controls sit in static/cdt.
    scripts = [
        f for f in [*sorted(STATIC.glob("*.js")), *sorted(STATIC.glob("cdt/*.js"))] if f.name != "app.js"
    ]
    modules = {}
    for f in scripts:
        rel = f.relative_to(STATIC).as_posix()
        modules[f"./static/{rel}"] = f"./static/{rel}?v={int(f.stat().st_mtime)}"
    imports = f'<script type="importmap">{json.dumps({"imports": modules})}</script>\n'
    page = page.replace('<script type="module"', imports + '<script type="module"', 1)
    home = os.environ.get("TRITON_HOME_URL")
    if home:
        # Hosted inside another site (e.g. Project Control): a way back to it in the header.
        label = os.environ.get("TRITON_HOME_LABEL") or "Home"
        link = f'<a class="home" href="{html.escape(home)}">&larr; {html.escape(label)}</a>'
        page = page.replace("</div></header>", link + "</div></header>", 1)
    return HTMLResponse(page)


# --- Reference data --------------------------------------------------------------


@app.get("/api/materials")
def materials() -> dict:
    return catalogue()


@app.get("/api/durability-defaults")
def durability_defaults(cover_code: str = "en1992", corrosion_code: str = "en1993_5", life: int = 50) -> dict:
    """Covers and corrosion allowances for the chosen codes and design life."""
    if life < 1:
        raise HTTPException(422, "Design life must be at least 1 year.")
    return durability.defaults(cover_code, corrosion_code, life)


@app.get("/api/schema/project")
def project_schema() -> dict:
    return Project.model_json_schema()


# --- Projects ----------------------------------------------------------------------


class SectionPin(BaseModel):
    """A section on the projects map: its site, its own pin if it has one, and what it holds."""

    id: str
    name: str
    site: str = ""
    lat: float | None = None
    lon: float | None = None
    kinds: list[str] = []
    locked: bool = False


class ProjectSummary(BaseModel):
    id: str
    name: str
    number: str
    sections: int
    elements: int
    updated_at: str
    client: str = ""
    location: str = ""
    sites: list[Site] = []
    section_pins: list[SectionPin] = []


class NewProject(BaseModel):
    info: ProjectInfo = ProjectInfo()
    design: DesignSettings | None = None
    section_name: str = "Section 1"
    element_names: list[str] = []
    usual: bool = Field(False, description="Start from the saved usual settings, when there are any.")


class UsualFrom(BaseModel):
    project_id: str


class NewSection(BaseModel):
    name: str
    copy_from: str | None = Field(None, description="A section whose settings the new one starts with.")


class ElementNames(BaseModel):
    names: list[str]


def _get(project_id: str) -> Project:
    try:
        return store().get(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "Project not found.") from None


def _section(project: Project, section_id: str) -> Section:
    try:
        return project.section(section_id)
    except KeyError:
        raise HTTPException(404, "Section not found.") from None


@app.get("/api/projects")
def list_projects() -> list[ProjectSummary]:
    housekeeping()
    return [
        ProjectSummary(
            id=p.id,
            name=p.info.name,
            number=p.info.number,
            sections=len(p.sections),
            elements=sum(len(s.elements) for s in p.sections),
            updated_at=p.updated_at,
            client=p.info.client,
            location=p.info.location,
            sites=p.info.sites,
            section_pins=[
                SectionPin(
                    id=s.id,
                    name=s.name,
                    site=s.location.site,
                    lat=s.location.lat,
                    lon=s.location.lon,
                    kinds=[e.kind for e in s.elements.values()],
                    locked=s.locked,
                )
                for s in p.sections
            ],
        )
        for p in store().list()
    ]


@app.post("/api/projects", status_code=201)
def create_project(body: NewProject) -> Project:
    section = Section(name=body.section_name)
    section.add_elements(body.element_names)
    shared: dict = {}
    saved = store().load_usual() if body.usual else None
    if saved:
        try:
            shared = {k: Project.model_fields[k].annotation.model_validate(saved[k]) for k in USUAL}
        except (KeyError, ValidationError):
            raise HTTPException(
                409, "The usual settings were saved by another version of Triton: save them again."
            ) from None
    if body.design is not None or "design" not in shared:
        shared["design"] = body.design or DesignSettings()
    project = Project(info=body.info, sections=[section], **shared)
    return store().save(project)


# The settings kept as the usual ones: everything the sections share but the approach slab and the
# quay furniture, which belong to one berth.
USUAL = ("design", "prices", "drawings")


@app.get("/api/usual-settings")
def usual_settings() -> dict | None:
    """Which project the usual settings were saved from, and when (None: none saved)."""
    saved = store().load_usual()
    return None if saved is None else {k: saved.get(k) for k in ("project", "saved_at")}


@app.put("/api/usual-settings")
def save_usual_settings(body: UsualFrom) -> dict:
    """Keep a project's design settings, prices and drawing names for new projects to start from."""
    project = _get(body.project_id)
    data = project.model_dump(mode="json", include=set(USUAL))
    store().save_usual({"project": project.info.name, "saved_at": clock.stamp(), **data})
    return usual_settings()


@app.delete("/api/usual-settings", status_code=204)
def forget_usual_settings() -> None:
    store().save_usual(None)


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> Project:
    return _get(project_id)


@app.get("/api/projects/{project_id}/project.trt")
def download_project(
    project_id: str, section: str | None = None, parts: str | None = None, only: str | None = None
) -> StreamingResponse:
    """The whole project as one file (.trt) to send to someone: settings, sections, workbooks, results
    and trials. ``section`` (an id) keeps one section; ``parts`` (comma separated: workbook, rows,
    results) what of it goes in (Storage tab links); ``only`` (comma separated: deck, beams, piles,
    walls) the workbook's sheets of those elements alone, a lighter file to send for checking."""
    project = _get(project_id)
    chosen = package.PARTS
    if parts:
        chosen = tuple(p for p in package.PARTS if p in {x.strip() for x in parts.split(",")})
        if not chosen:
            raise HTTPException(400, f"Parts are {', '.join(package.PARTS)}.")
    groups = None
    if only:
        groups = tuple(g for g in package.GROUPS if g in {x.strip() for x in only.split(",")})
        if not groups:
            raise HTTPException(400, f"Element groups are {', '.join(package.GROUPS)}.")
    name = ""
    if section is not None:
        found = next((s for s in project.sections if s.id == section), None)
        if found is None:
            raise HTTPException(404, "Section not found.")
        name = found.name
    f, size = package.spool(store(), project, [section] if section else None, chosen, groups)
    file = package.file_name(project, name, chosen, groups)

    def chunks():
        with f:
            while block := f.read(1024 * 1024):
                yield block

    return StreamingResponse(
        chunks(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{file}"',
            "Content-Length": str(size),
        },
    )


class OpenProject(BaseModel):
    # ask: say if a project already has this name; keep: open it beside it (named "… (2)");
    # replace: open it and delete the project ``replace_id``.
    if_exists: Literal["ask", "keep", "replace"] = "ask"
    replace_id: str | None = None


@app.post("/api/projects/open/{upload_id}")
def open_project(upload_id: str, body: OpenProject) -> dict:
    """Open an uploaded .trt as a project on the server. When a project has its name and nothing was
    decided, the answer lists them (``exists``) and the upload stays for the second call."""
    d = _upload_dir(upload_id)
    path = _upload_file(d)
    if path.suffix != package.SUFFIX:
        raise HTTPException(400, "Open a Triton project file (.trt).")
    try:
        head = package.peek(path)
    except package.BadPackage as e:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, str(e)) from e
    same = [p for p in store().list() if p.info.name == head["name"]]
    if same and body.if_exists == "ask":
        return {
            "name": head["name"],
            "exists": [{"id": p.id, "name": p.info.name, "updated_at": p.updated_at} for p in same],
        }
    old = None
    if body.if_exists == "replace":
        old = next((p for p in same if p.id == body.replace_id), None)
        if old is None:
            raise HTTPException(409, "The project to replace is not here any more. Open the file again.")
    name = head["name"] if body.if_exists == "replace" else package.unique_name(store(), head["name"])
    try:
        with _Progress(upload_id) as tell:
            project, notes = package.open_package(store(), path, name, tell)
    except package.BadPackage as e:
        raise HTTPException(400, str(e)) from e
    finally:
        shutil.rmtree(d, ignore_errors=True)
    if old is not None:
        store().delete(old.id)
    return {"id": project.id, "name": project.info.name, "notes": notes, "replaced": old is not None}


@app.get("/api/projects/{project_id}/method")
def project_method(project_id: str) -> dict:
    """The Method tab: how each kind of element in the project is designed, and the options in use."""
    return method.view(_get(project_id))


def _locked_text(sections: list[Section]) -> str:
    names = ", ".join(s.name for s in sections)
    one = len(sections) == 1
    since = "it was" if one else "they were"
    return f"{names} {'is' if one else 'are'} locked since {since} designed. Press Unlock to edit first."


def _model(p: Project) -> dict:
    """What the lock protects: everything the design depends on (not prices, costing or drawing names)."""
    d = p.model_dump(
        mode="json", exclude={"locked", "created_at", "updated_at", "prices", "drawings", "furniture"}
    )
    d.pop("info")  # names, numbers and who designed it: open to edit at any time
    for s in d["sections"]:
        s.pop("name", None)  # a section's name is not a design input (fresh leaves it out too)
        s.pop("costing", None)
        s.pop("checks", None)  # the checker's status is not a design input
        s.pop("displacements", None)  # typed in as received, checked as they are
        s.pop("deflection", None)  # how the Design tab estimates displacements
        s.pop("user_cages", None)  # set on the Design tab, then checked
        s.pop("beam_cages", None)
        s.pop("slab_strips", None)
        s.pop("drawn", None)  # a drawing's bars entered on the Design tab, then checked
        s.pop("clashes", None)  # the Clashes tab never changes the design
        s.pop("furniture", None)  # designed on its own tab, from the element design
        s.pop("site", None)  # seabed, water and soil as drawn in 3D
        s.pop("existing", None)  # the quay already on site: drawn and checked, never designed
        s.pop("sequence", None)  # the construction sequence
        s.pop("location", None)  # where the section is on the map
        s.pop("drawings_raise", None)  # the drawings' levels only: the design stays in model levels
        s.pop("locked", None)
        for el in s.get("elements", {}).values():  # a sheet pile wall's "ignore N or Q", ticked on its card
            if el.get("kind") == "sheet_pile_wall":
                el.pop("ignore", None)
    return d


def _unlocked(project: Project, section_id: str | None = None) -> Project:
    """The project, if what is changed is open: one section's inputs (``section_id``), else the shared ones,
    which are read only while any section is locked."""
    held = [s for s in project.sections if s.locked and section_id in (None, s.id)]
    if held:
        raise HTTPException(409, _locked_text(held))
    return project


@app.put("/api/projects/{project_id}")
def update_project(project_id: str, body: Project) -> Project:
    with store().project_lock(project_id):
        return _update_project(project_id, body)


def _update_project(project_id: str, body: Project) -> Project:
    existing = _get(project_id)
    if body.id != project_id:
        raise HTTPException(400, "Project id in the body does not match the URL.")
    _refuse_stale(existing, body)
    gone = {s.id for s in body.sections}
    _refuse_designing(project_id, [s for s in existing.sections if s.id not in gone])
    _hold_locks(existing, body)
    body.created_at = existing.created_at
    _stamp_multipliers(existing, body)
    # The Clashes tab saves its own settings and what-ifs; a page holding older ones never undoes them.
    clash = {s.id: (s.clashes, s.checks) for s in existing.sections}
    for s in body.sections:
        if s.id in clash:
            s.clashes, s.checks = clash[s.id]
    saved = store().save(body)
    kept = {s.id for s in saved.sections}
    for s in existing.sections:
        if s.id not in kept:
            with store().section_lock(project_id, s.id):
                store().delete_section_files(project_id, s.id)
    _drop_stale(project_id, saved)
    return saved


STALE = (
    "This project changed in another window or tab since this page loaded it (a section was designed "
    "there). Reload the page to see it, then make your change again."
)


def _refuse_stale(existing: Project, body: Project) -> None:
    """A page loaded before a design in another window still shows that section open: its save would
    unlock it (and change its inputs) with the results kept. A save older than the project that would
    unlock a section locked now is refused, to be reloaded. Its other saves go ahead as before (the
    page does not hear of every save on the server: checks, clash settings), and a save that sends no
    time (older pages, scripts) is not checked."""
    if "updated_at" not in body.model_fields_set:
        return
    if clock.order(body.updated_at) >= clock.order(existing.updated_at):
        return
    now = {s.id: s for s in body.sections}
    unlock_all = existing.locked and not body.locked
    for s in existing.sections:
        new = now.get(s.id)
        unlocks = (unlock_all or ("locked" in new.model_fields_set and not new.locked)) if new else False
        if s.locked and unlocks:
            raise HTTPException(409, STALE)


def _hold_locks(existing: Project, body: Project) -> None:
    """Each designed section is locked on its own (Ahmed, 2026-09-26): its inputs stay as designed until
    it is unlocked, while the other sections can change. The shared settings stay as they are while any
    section is locked. Unlock on a shared tab (the project's lock off) unlocks every section."""
    was = {s.id: s.locked for s in existing.sections}
    unlock_all = existing.locked and not body.locked
    for s in body.sections:
        if unlock_all:
            s.locked = False
        elif "locked" not in s.model_fields_set:  # a page from before sections were locked one by one
            s.locked = was.get(s.id, False)
    now = {s.id: s.locked for s in body.sections}
    held = [s for s in existing.sections if s.locked and now.get(s.id, True)]
    if held:
        old, new = _model(existing), _model(body)
        before = {s["id"]: s for s in old.pop("sections")}
        after = {s["id"]: s for s in new.pop("sections")}
        changed = [s for s in held if before[s.id] != after.get(s.id)]
        if changed or old != new:
            raise HTTPException(409, _locked_text(changed or held))
    body.locked = any(now.values())


def _stamp_multipliers(existing: Project, body: Project) -> None:
    """Each load multiplier remembers when it last changed, so tabs uploaded after it show up. Its note
    is left out: editing the note does not change the results, so it does not stamp the multiplier
    again nor put the results out of date (Ahmed, 2026-09-27)."""
    before = {s.id: s for s in existing.sections}
    now = _now()
    for section in body.sections:
        old = before.get(section.id)
        kept = {(r.factor, tuple(r.sheets)): r.applied_at for r in old.load_factors} if old else {}
        for rule in section.load_factors:
            key = (rule.factor, tuple(rule.sheets))
            rule.applied_at = kept[key] if key in kept else now


def _drop_stale(project_id: str, project: Project) -> None:
    """Unlocked to edit, results that no longer match their inputs are deleted rather than kept out of
    date: only what a change affects goes (all of a section's for a shared input), so the others can
    still be used and the changed elements designed on their own."""
    for section in project.sections:
        if section.locked:  # its inputs are as designed
            continue
        with store().section_lock(project_id, section.id):
            _drop_stale_section(project_id, project, section)


def _drop_stale_section(project_id: str, project: Project, section: Section) -> None:
    results = store().load_results(project_id, section.id)
    if not results:
        return
    now = fresh.fingerprint(project, section, store().workbook_summary(project_id, section.id))
    changed, stale = fresh.status(results, now, fresh.names(project, section), fresh.supports(section))
    designed = {e["element"] for e in fresh._designed(results)}
    gone = designed & set(stale)
    if changed is None or not gone:
        return
    if gone == designed:
        store().delete_results(project_id, section.id)
        return
    for kind in fresh.KINDS:
        results[kind] = [e for e in results.get(kind) or [] if e["element"] not in gone]
    for name in gone:
        (results.get("element_inputs") or {}).pop(name, None)
    store().save_results(project_id, section.id, results)


@app.get("/api/projects/{project_id}/storage")
def project_storage(project_id: str) -> dict:
    """Space each section takes: workbook, rows kept for editing, design results."""
    project = _get(project_id)
    used = store().usage(project_id, [s.id for s in project.sections])
    sections = [{"id": s.id, "name": s.name, **used[s.id]} for s in project.sections]
    return {
        "sections": sections,
        "total": sum(x["total"] for x in sections),
        "results": sum(x["results"] for x in sections),
    }


class DuplicateProject(BaseModel):
    name: str | None = None


@app.post("/api/projects/{project_id}/duplicate")
def duplicate_project(project_id: str, body: DuplicateProject) -> Project:
    """A copy of the whole project (sections, workbooks, results, trials), named ``name`` or "… copy"."""
    project = _get(project_id)
    name = (body.name or "").strip() or f"{project.info.name} copy"
    return store().duplicate(project.id, package.unique_name(store(), name))


@app.delete("/api/projects/{project_id}", status_code=204)
def delete_project(project_id: str) -> None:
    try:
        store().delete(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "Project not found.") from None


# --- Sections ----------------------------------------------------------------------


# What belongs to a section's workbook rather than its settings: not copied to a new section.
WORKBOOK_OWN = {
    "id",
    "name",
    "sheet_map",
    "combination_map",
    "review",
    "excluded_peaks",
    "user_cages",
    "beam_cages",
    "slab_strips",
    "drawn",
}


@app.post("/api/projects/{project_id}/sections", status_code=201)
def add_section(project_id: str, body: NewSection) -> Project:
    with store().project_lock(project_id):
        return _add_section(project_id, body)


def _add_section(project_id: str, body: NewSection) -> Project:
    project = _get(project_id)  # a new section is open to edit, whatever the others' locks
    if any(s.name.strip().lower() == body.name.strip().lower() for s in project.sections):
        raise HTTPException(400, f"There is already a section called '{body.name}'.")
    settings = {}
    if body.copy_from:
        settings = _section(project, body.copy_from).model_dump(
            mode="json", exclude=WORKBOOK_OWN | {"locked", "checks"}
        )
        # The checker's statuses and the clash what-ifs and choices are about the other section's
        # results and pile heads: the new section starts with none (its clash settings are copied).
        for k in ("whatifs", "choices"):
            (settings.get("clashes") or {}).pop(k, None)
    try:
        section = Section.model_validate({**settings, "name": body.name})
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False, include_context=False)) from None
    project.sections.append(section)
    return store().save(project)


@app.delete("/api/projects/{project_id}/sections/{section_id}")
def delete_section(project_id: str, section_id: str) -> Project:
    with store().project_lock(project_id):
        project = _unlocked(_get(project_id), section_id)
        section = _section(project, section_id)
        if len(project.sections) == 1:
            raise HTTPException(400, "A project needs at least one section.")
        # Its design saves its results under the section's lock: deleted in between, they would be kept
        # for a section that is gone.
        with store().section_lock(project_id, section_id):
            _refuse_designing(project_id, [section])
            project.sections = [s for s in project.sections if s.id != section_id]
            saved = store().save(project)
            store().delete_section_files(project_id, section_id)
        return saved


def _refuse_designing(project_id: str, sections: list[Section]) -> None:
    """A section whose design is running is not deleted: 409."""
    for section in sections:
        if _designing(f"design-{project_id}-{section.id}"):
            raise HTTPException(409, f"{section.name} is being designed: stop it first.")


@app.post("/api/projects/{project_id}/sections/{section_id}/elements")
def add_elements(project_id: str, section_id: str, body: ElementNames) -> dict:
    with store().project_lock(project_id):
        project = _unlocked(_get(project_id), section_id)
        added = _section(project, section_id).add_elements(body.names)
        store().save(project)
    return {"added": added, "project": project}


# --- Workbooks ------------------------------------------------------------------------


def _suffix(filename: str) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED:
        raise HTTPException(400, f"Upload a .xlsb, .xlsx or .xlsm file (got '{suffix or 'no extension'}').")
    return suffix


def _import_path(path: Path, progress: Callable[[float, str], None] | None = None) -> ImportResult:
    try:
        return import_workbook(path, progress)
    except UnsupportedWorkbook as e:
        raise HTTPException(400, str(e)) from e
    except Stopped:
        raise
    except Exception as e:  # corrupt or password-protected files
        raise HTTPException(400, f"Could not read the workbook: {e}") from e


def _import_upload(file: UploadFile) -> ImportResult:
    suffix = _suffix(file.filename or "")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"upload{suffix}"
        with path.open("wb") as out:
            shutil.copyfileobj(file.file, out, length=1024 * 1024)
        return _import_path(path)


# --- Progress of long steps -------------------------------------------------------------------
# Reading a whole project's workbook or designing a section takes a while. The step writes how far
# it has got to a small file; the page asks for it (from another worker) to show a percentage and
# the time left.

PROGRESS_KEY = re.compile(r"[0-9a-zA-Z_-]{1,80}")


def _progress_path(key: str) -> Path:
    if not PROGRESS_KEY.fullmatch(key):
        raise HTTPException(404, "No such step.")
    root = Path(os.environ.get("TRITON_DATA_DIR", "data")) / "progress"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{key}.json"


@app.exception_handler(Stopped)
def _stopped(_request: Request, _exc: Stopped) -> JSONResponse:
    return JSONResponse({"detail": "Stopped."}, status_code=409)


@app.middleware("http")
async def _coded_errors(request: Request, call_next):
    """An unexpected error answers with a code (and what it was, and where), its traceback kept
    under that code: the page shows it, so it can be reported and looked up."""
    try:
        return await call_next(request)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(errors_mod.record(exc, request.method, request.url.path), status_code=500)


@app.get("/api/errors/{code}")
def error_details(code: str) -> Response:
    """The traceback kept under an error's code."""
    text = errors_mod.read(code)
    if text is None:
        raise HTTPException(404, "No error with that code (only the newest 100 are kept).")
    return Response(text, media_type="text/plain; charset=utf-8")


class _Progress:
    def __init__(self, key: str) -> None:
        self.path, self.started, self.written, self.step = _progress_path(key), time.time(), 0.0, ""
        self.stop = self.path.with_suffix(".stop")
        self.stop.unlink(missing_ok=True)  # a Stop pressed on an earlier run
        self.stoppable = True
        self(0.0, "Starting")

    def asked(self) -> bool:
        """Whether Stop was pressed on this step."""
        return self.stoppable and self.stop.exists()

    def __call__(self, fraction: float, step: str) -> None:
        if self.asked():
            raise Stopped
        now = time.time()
        # The first step after "Starting" always shows (it came too soon and was dropped, so a
        # comparison said "Starting" all through its first design).
        if now - self.written < 0.5 and 0 < fraction < 1 and self.step != "Starting":
            return
        self.written, self.step = now, step
        atomic.write_text(
            self.path, json.dumps({"fraction": round(fraction, 4), "step": step, "started": self.started})
        )

    def __enter__(self) -> _Progress:
        return self

    def __exit__(self, *_: object) -> None:
        self.path.unlink(missing_ok=True)
        self.stop.unlink(missing_ok=True)


@app.post("/api/progress/{key}/stop", status_code=202)
def stop(key: str) -> dict:
    """Ask a running step to stop; it stops at its next sheet or element."""
    path = _progress_path(key)
    if not path.exists():
        raise HTTPException(404, "Not running.")
    path.with_suffix(".stop").touch()
    return {"stopping": True}


@app.get("/api/progress/{key}")
def progress(key: str) -> dict:
    path = _progress_path(key)
    try:
        state = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise HTTPException(404, "Not running.") from e
    elapsed = time.time() - state["started"]
    fraction = state["fraction"]
    remaining = elapsed * (1 - fraction) / fraction if fraction >= 0.03 and elapsed >= 2 else None
    return {
        "fraction": fraction,
        "step": state["step"],
        "elapsed_s": round(elapsed),
        "remaining_s": None if remaining is None else round(remaining),
    }


# --- Uploads in pieces --------------------------------------------------------------------
# Hosts cap the size of one request (PythonAnywhere at about 100 MB), and a whole project's
# workbook can be larger. The browser sends it in pieces to /api/uploads/{id}, then asks for it
# to be checked or kept by that id. A finished or abandoned upload is deleted.


def _uploads() -> Path:
    root = Path(os.environ.get("TRITON_DATA_DIR", "data")) / "uploads"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _upload_dir(upload_id: str) -> Path:
    d = _uploads() / upload_id
    if not UPLOAD_ID.fullmatch(upload_id) or not d.is_dir():
        raise HTTPException(404, "That upload is not here (it may have expired). Upload the file again.")
    return d


class NewUpload(BaseModel):
    filename: str
    size: int = 0


@app.post("/api/uploads", status_code=201)
def start_upload(body: NewUpload) -> dict:
    is_project = Path(body.filename or "").suffix.lower() == package.SUFFIX
    suffix = package.SUFFIX if is_project else _suffix(body.filename)
    housekeeping(force=True)  # abandoned uploads and the like
    upload_id = secrets.token_hex(16)
    d = _uploads() / upload_id
    d.mkdir()
    (d / "name").write_text(body.filename, "utf-8")
    (d / f"data{suffix}").touch()
    return {"id": upload_id, "received": 0}


@app.delete("/api/uploads/{upload_id}", status_code=204)
def drop_upload(upload_id: str) -> Response:
    shutil.rmtree(_upload_dir(upload_id), ignore_errors=True)
    return Response(status_code=204)


def _upload_file(d: Path) -> Path:
    return next(d.glob("data.*"))


@app.put("/api/uploads/{upload_id}")
async def upload_piece(upload_id: str, request: Request, offset: int = 0) -> dict:
    """Append one piece at ``offset``. Sending a piece again (after a dropped connection) replaces it."""
    d = _upload_dir(upload_id)
    path = _upload_file(d)
    size = path.stat().st_size
    if offset > size or offset < 0:
        raise HTTPException(409, f"Expected a piece at byte {size}, got one at {offset}.")
    with path.open("r+b") as out:
        out.truncate(offset)
        out.seek(offset)
        async for chunk in request.stream():
            out.write(chunk)
        received = out.tell()
    return {"id": upload_id, "received": received}


# How long one reading step runs before it answers (a host ends requests that run too long).
READ_STEP_S = float(os.environ.get("TRITON_READ_STEP_S", "4"))


@app.post("/api/uploads/{upload_id}/read")
def read_upload(upload_id: str) -> dict:
    """Read the next few sheets of a joined upload; the page asks again until ``done``."""
    d = _upload_dir(upload_id)
    try:
        return read_step(d, _upload_file(d), READ_STEP_S)
    except UnsupportedWorkbook as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # corrupt or password-protected files
        raise HTTPException(400, f"Could not read the workbook: {e}") from e


def _take_upload(upload_id: str, keep: Callable[[str, ImportResult], dict] | None = None) -> dict:
    """Read the joined upload (progress under its id), or put together the sheets its reading steps
    kept, hand it to ``keep``, then delete it."""
    d = _upload_dir(upload_id)
    try:
        with _Progress(upload_id) as tell:
            filename = (d / "name").read_text("utf-8")
            if is_read(d):
                tell(0.9, "Checking the sheets")
                result = assemble(d)
            else:
                result = _import_path(_upload_file(d), tell)
            if keep is None:
                return {"file": filename, **result.summary()}
            tell(0.95, "Saving")
            return keep(filename, result)
    finally:
        shutil.rmtree(d, ignore_errors=True)


@app.post("/api/workbooks/check")
def check_workbook(file: UploadFile) -> dict:
    return {"file": file.filename, **_import_upload(file).summary()}


@app.post("/api/workbooks/check/{upload_id}")
def check_uploaded_workbook(upload_id: str) -> dict:
    return _take_upload(upload_id)


SECTION = "/api/projects/{project_id}/sections/{section_id}"


class CheckUpdate(BaseModel):
    status: Literal["designed", "comments", "checked", "approved"]
    by: str = ""
    comment: str = ""


@app.put(SECTION + "/checks/{element}")
def set_check(project_id: str, section_id: str, element: str, body: CheckUpdate) -> Project:
    """The checker's status for one element (open while the model is locked: it is not a design input)."""
    with store().project_lock(project_id):
        project = _get(project_id)
        section = _section(project, section_id)
        if element not in section.elements:
            raise HTTPException(404, f"No element named {element} in {section.name}.")
        results = store().load_results(project_id, section_id) or {}
        section.checks[element] = ElementCheck(
            status=body.status,
            by=body.by.strip(),
            comment=body.comment.strip(),
            at=_now(),
            design_run_at=results.get("run_at"),
        )
        return store().save(project)


def _keeper(project_id: str, section_id: str, mode: str) -> Callable[[str, ImportResult], dict]:
    """Saves an uploaded workbook into a section: replacing its workbook, or (``update``, ``add``)
    brought into the one it has; see ``merge_workbooks``."""
    section = _section(_unlocked(_get(project_id), section_id), section_id)
    if mode not in MERGE_MODES:
        raise HTTPException(422, "mode is replace, update or add.")

    def keep(filename: str, result: ImportResult) -> dict:
        old = store().load_workbook(project_id, section_id) if mode != "replace" else None
        if old is None:
            store().save_workbook(project_id, section_id, filename, result)
            return section_workbook(project_id, section_id)
        mapping = {k: v.model_dump() for k, v in section.sheet_map.items()}
        merged, what = merge_workbooks(old, result, mode, mapping)
        before = (store().workbook_summary(project_id, section_id) or {}).get("file") or "workbook"
        new = [r.split(" → ")[-1] for r in what["replaced"]] + list(what["added"])
        store().save_workbook(
            project_id, section_id, f"{before} + {filename}", merged, replace=False, new_sheets=new
        )
        renamed = _carry_renamed_sheets(project_id, section_id, what["replaced"])
        merged_what = {**what, "renamed": renamed} if renamed else what
        return {**section_workbook(project_id, section_id), "merged": merged_what}

    return keep


def _carry_renamed_sheets(project_id: str, section_id: str, replaced: list[str]) -> list[str]:
    """A tab replaced by one of another name ("old → new") keeps its load multiplier and its
    mapping under the new name, so it is multiplied once, as before."""
    pairs = [r.split(" → ") for r in replaced if " → " in r]
    if not pairs:
        return []
    with store().project_lock(project_id):
        project = _get(project_id)
        section = _section(project, section_id)
        out = []
        for old, new in pairs:
            for rule in section.load_factors:
                if old in rule.sheets:
                    rule.sheets = [new if n == old else n for n in rule.sheets]
                    out.append(f"{old} → {new}: ×{rule.factor:g} kept")
            if old in section.sheet_map and new not in section.sheet_map:
                section.sheet_map[new] = section.sheet_map.pop(old)
        store().save(project)
    return out


class SheetNames(BaseModel):
    sheets: list[str] = Field(min_length=1)


@app.delete(SECTION + "/workbook", status_code=204)
def delete_workbook(project_id: str, section_id: str) -> Response:
    """Delete the section's whole workbook and its results, back to a blank section."""
    _section(_unlocked(_get(project_id), section_id), section_id)
    store().delete_workbook(project_id, section_id)
    return Response(status_code=204)


@app.post(SECTION + "/workbook/delete")
def delete_workbook_sheets(project_id: str, section_id: str, body: SheetNames) -> dict:
    """Delete some tabs of the section's workbook; the rest is checked again."""
    _section(_unlocked(_get(project_id), section_id), section_id)
    wb = store().load_workbook(project_id, section_id)
    if wb is None:
        raise HTTPException(404, "No workbook uploaded for this section yet.")
    names = set(body.sheets)
    unknown = names - {s.name for s in wb.sheets}
    if unknown:
        raise HTTPException(404, f"No sheet named {', '.join(sorted(unknown))} in this section's workbook.")
    if names >= {s.name for s in wb.sheets}:
        store().delete_workbook(project_id, section_id)
        return {"deleted": sorted(names), "workbook": None}
    summary = store().workbook_summary(project_id, section_id) or {}
    store().save_workbook(
        project_id, section_id, summary.get("file") or "workbook", drop_sheets(wb, names), replace=False
    )
    store().drop_raw(project_id, section_id, names)
    return {"deleted": sorted(names), "workbook": section_workbook(project_id, section_id)}


@app.post(SECTION + "/workbook")
def upload_section_workbook(
    project_id: str, section_id: str, file: UploadFile, mode: str = "replace"
) -> dict:
    keep = _keeper(project_id, section_id, mode)
    return keep(file.filename or "workbook", _import_upload(file))


@app.post(SECTION + "/workbook/{upload_id}")
def keep_uploaded_workbook(project_id: str, section_id: str, upload_id: str, mode: str = "replace") -> dict:
    return _take_upload(upload_id, _keeper(project_id, section_id, mode))


def _sheet_map(section: Section) -> dict[str, dict]:
    return {k: v.model_dump() for k, v in section.sheet_map.items()}


def _sizes(section: Section) -> dict[str, str]:
    """Which elements are alike, for the point-count check: piles by diameter, king piles by tube."""
    out = {}
    for name, e in section.elements.items():
        if isinstance(e, PileInput):
            out[name] = f"Ø{e.diameter:g} piles"
        elif isinstance(e, CombiWallInput):
            out[name] = f"Ø{e.tube_diameter:g} king piles"
    return out


def _view(raw: ImportResult, section: Section) -> ImportResult:
    """The workbook as the section reads it."""
    return apply_section(
        raw,
        _sheet_map(section),
        section.combinations,
        section.combination_map,
        section.review,
        _sizes(section),
    )


def _workbook(project_id: str, section: Section) -> ImportResult | None:
    """The section's stored workbook as the section reads it: its sheet mapping applied and each
    combination read as one of the section's load combinations. The axis findings are kept once
    worked out (seconds on a big workbook), so each design step, tab and report reuses them."""
    summary = store().workbook_summary(project_id, section.id)
    # Worked out before reading the workbook: one saved meanwhile is then kept under a key that
    # no longer matches, never the other way round.
    last = None if summary is None else _last_view_key(project_id, section, summary)
    hit = _last_view(last)
    if hit is not None:
        return hit
    wb = store().load_workbook(project_id, section.id)
    return None if wb is None else _kept_view(project_id, section, wb, last)


# The last few workbooks as their sections read them, kept in this worker: opening one on a big
# workbook reads and checks every sheet (over a minute on a 10-sheet workbook), and a tab asks for
# it several times. Each is keyed by everything it is read from, so any change reads it again, and
# handed out as a copy, so no caller can change what the next one gets.
_LAST_VIEWS: OrderedDict[tuple, ImportResult] = OrderedDict()
_LAST_VIEWS_KEEP = 2
_LAST_VIEWS_LOCK = threading.Lock()


def _last_view_key(project_id: str, section: Section, summary: dict) -> tuple | None:
    d = store()._dir(project_id, section.id)
    for name in ("workbook.pkl.gz", "workbook.pkl"):
        with contextlib.suppress(OSError):
            st = (d / name).stat()
            return (
                str(store().root.resolve()),
                project_id,
                section.id,
                _view_key(summary, section),
                summary.get("uploaded_at"),
                name,
                st.st_mtime_ns,
                st.st_size,
            )
    return None


def _last_view(key: tuple | None) -> ImportResult | None:
    if key is None:
        return None
    with _LAST_VIEWS_LOCK:
        view = _LAST_VIEWS.get(key)
        if view is None:
            return None
        _LAST_VIEWS.move_to_end(key)
    return copy.deepcopy(view)


def _keep_last_view(key: tuple | None, view: ImportResult) -> None:
    if key is None:
        return
    view = copy.deepcopy(view)
    with _LAST_VIEWS_LOCK:
        _LAST_VIEWS[key] = view
        _LAST_VIEWS.move_to_end(key)
        while len(_LAST_VIEWS) > _LAST_VIEWS_KEEP:
            _LAST_VIEWS.popitem(last=False)


def _kept_view(
    project_id: str, section: Section, wb: ImportResult, last: tuple | None = None
) -> ImportResult:
    """``_view`` of the stored workbook, with its axis findings kept for the next time (and the
    view itself in this worker, under ``last``)."""
    summary = store().workbook_summary(project_id, section.id) or {}
    key = _view_key(summary, section)
    kept = store().load_axes(project_id, section.id, key)
    view = apply_section(
        wb,
        _sheet_map(section),
        section.combinations,
        section.combination_map,
        section.review,
        _sizes(section),
        axes=kept,
    )
    if kept is None:
        store().save_axes(project_id, section.id, key, view.found_axes)
    _keep_last_view(last, view)
    return view


def _phases(project: Project, section: Section) -> ImportResult | None:
    """Every sheet of the stored workbook when a phase is picked under 'Movement from' (the end of
    construction): it need not be one of the section's load combinations."""
    if not section.deflection.baseline.strip():
        return None
    raw = store().load_workbook(project.id, section.id)
    if raw is None:
        return None
    return apply_section(raw, _sheet_map(section), None, None, section.review, _sizes(section))


def _deflections(project: Project, section: Section, wb: ImportResult, results: dict | None) -> dict:
    """The estimated displacements, measured from the phase picked under 'Movement from', if any."""
    return estimate_deflections(project.design, section, wb, results, _phases(project, section))


# The checked workbook depends on the stored workbook, the section's reading of it and this code;
# it is kept once worked out, so opening the Workbook tab again only reads a file.
_CODE = hashlib.sha1(
    b"".join(p.read_bytes() for p in sorted(Path(__file__).parent.rglob("*.py")))
).hexdigest()[:12]


def _view_key(summary: dict, section: Section) -> str:
    what = {
        "code": _CODE,
        "version": summary.get("version"),
        "sheet_map": _sheet_map(section),
        "combinations": section.combinations,
        "combination_map": section.combination_map,
        "review": section.review,
        "sizes": _sizes(section),
        "elements": list(section.elements),
    }
    return hashlib.sha1(json.dumps(what, sort_keys=True, default=str).encode()).hexdigest()


@app.get(SECTION + "/workbook")
def section_workbook(
    project_id: str, section_id: str, progress: str | None = None, fresh: bool = False
) -> dict:
    """The section's workbook as it reads it; ``fresh`` checks it again even if nothing changed."""
    section = _section(_get(project_id), section_id)
    summary = store().workbook_summary(project_id, section_id)
    if summary is None:
        raise HTTPException(404, "No workbook uploaded for this section yet.")
    key = _view_key(summary, section)
    kept = None if fresh else store().load_view(project_id, section_id, key)
    if kept is not None:
        return kept
    with _Progress(progress) if progress else contextlib.nullcontext(lambda *_: None) as tell:
        tell(0.02, "Loading the workbook")
        raw = store().load_workbook(project_id, section_id)
        if raw is None:
            return summary
        tell(0.35, "Checking the sheets for this section")
        wb = _kept_view(project_id, section, raw)
        tell(0.8, "Checking the load combinations")
        summary = {**summary, **wb.summary(), "sheet_map": list(section.sheet_map)}
        check = combination_check(
            apply_mapping(raw, _sheet_map(section)), section.combinations, section.combination_map
        )
        summary["combination_check"] = check
        summary["suggestions"] = suggest(summary["sheets"], list(section.elements), section.combinations)
        tell(0.95, "Keeping the result")
        store().save_view(project_id, section_id, key, summary)
    return summary


@app.get(SECTION + "/workbook/brief")
def section_workbook_brief(project_id: str, section_id: str) -> dict:
    """What the section's workbook is, without reading it: the file, when it was uploaded, its tabs
    and its warnings (as the section reads them when that is already worked out, else as found on
    upload)."""
    section = _section(_get(project_id), section_id)
    summary = store().workbook_summary(project_id, section_id)
    if summary is None:
        raise HTTPException(404, "No workbook uploaded for this section yet.")
    kept = store().load_view(project_id, section_id, _view_key(summary, section))
    counts = (kept or summary).get("counts") or {}
    return {
        "file": summary.get("file"),
        "uploaded_at": summary.get("uploaded_at"),
        "sheets": [{"name": s["name"]} for s in summary.get("sheets", [])],
        "elements": summary.get("elements", []),
        "counts": counts,
        "checked": kept is not None,
    }


# --- Sheets as read, to see and edit where a warning is ----------------------------------------

SHEET_PAGE = 200


def _raw_sheet(project_id: str, section: Section, name: str) -> tuple[ImportResult, list]:
    wb = store().load_workbook(project_id, section.id)
    if wb is None:
        raise HTTPException(404, "No workbook uploaded for this section yet.")
    if not any(s.name == name for s in wb.sheets):
        raise HTTPException(404, f"No sheet named '{name}' in this section's workbook.")
    return wb, store().load_raw(project_id, section.id, name)


def _cell(v):
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


@app.get(SECTION + "/workbook/sheet")
def workbook_sheet(
    project_id: str,
    section_id: str,
    name: str,
    start: int | None = None,
    show: Literal["all", "flagged"] = "all",
    code: str | None = None,
    sort: int | None = None,
    desc: bool = False,
) -> dict:
    """A page of a sheet's rows as read, with the rows each warning points at; ``start`` is the
    0-based row to begin at (default: a little above the first flagged row).

    A view (``show`` flagged rows, only those of a warning ``code``, ``sort`` by a 0-based column)
    lists the data rows under the header in that order; ``start`` is then a place in that list.
    It only changes what is shown: every row keeps its Excel number."""
    section = _section(_get(project_id), section_id)
    wb, raw = _raw_sheet(project_id, section, name)
    sheet = next(s for s in wb.sheets if s.name == name)
    issues = [i for i in sheet.issues + wb.issues if i.sheet == name]
    flags: dict[int, list[dict]] = {}
    for i in issues:
        for r in i.rows:
            flags.setdefault(r, []).append(
                {
                    "id": i.id,
                    "code": i.code,
                    "severity": i.severity.value,
                    "message": " ".join(filter(None, [i.message, (getattr(i, "notes", None) or {}).get(r)])),
                    "decision": section.review.get(i.id),
                }
            )
    if raw is None:  # uploaded before the rows were kept: show the rows as cleaned
        f = sheet.frame
        cols = [c for c in f.columns if c != "excel_row"]
        by_row = (
            {int(r["excel_row"]): [_cell(r[c]) for c in cols] for _, r in f.iterrows()} if not f.empty else {}
        )
        last = max(by_row, default=0)
        rows = [[*cols]] + [by_row.get(n, []) for n in range(2, last + 1)]
        editable = False
    else:
        rows, editable = raw, True
    header = next((n for n, r in enumerate(rows[:200]) if is_header(r)), None) if editable else 0
    view = show == "flagged" or code is not None or sort is not None
    if view:
        numbers = [n + 1 for n in range((header or -1) + 1, len(rows)) if not is_header(rows[n])]
        if show == "flagged" or code:
            numbers = [n for n in numbers if any(code in (None, f["code"]) for f in flags.get(n, []))]
        if sort is not None:
            # Numbers in order, then text, then empty cells (still in Excel order), either way round.
            nums, texts, empties = [], [], []
            for n in numbers:
                v = rows[n - 1][sort] if sort < len(rows[n - 1]) else None
                if v is None or (isinstance(v, str) and not v.strip()):
                    empties.append(n)
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    nums.append((v, n))
                else:
                    try:
                        nums.append((float(str(v).strip()), n))
                    except ValueError:
                        texts.append((str(v).strip().lower(), n))
            nums.sort(key=lambda x: x[0], reverse=desc)  # stable: equal values stay in Excel order
            texts.sort(key=lambda x: x[0], reverse=desc)
            numbers = [n for _, n in nums] + [n for _, n in texts] + empties
        start = max(0, min(start or 0, max(len(numbers) - 1, 0)))
    else:
        first = min(flags, default=1) - 1
        if start is None:
            start = max(0, first - 5)
        start = max(0, min(start, max(len(rows) - 1, 0)))
        numbers = list(range(1, len(rows) + 1))
    shown = numbers[start : start + SHEET_PAGE]
    page = [[_cell(v) for v in rows[n - 1]] for n in shown]
    head_cells = [_cell(v) for v in rows[header]] if header is not None and rows else []
    width = max([len(r) for r in page] + [len(head_cells)], default=0)
    return {
        "name": name,
        "start": start,
        "numbers": shown,
        "view": view,
        "total": len(numbers),
        "width": width,
        "rows": page,
        "header_row": header + 1 if header is not None else None,
        "header": head_cells,
        "flags": {str(k): v for k, v in flags.items()},
        "flagged_rows": sorted(flags),
        "issues": [
            {**i.to_dict(), "choices": choices(i.code), "decision": section.review.get(i.id)} for i in issues
        ],
        "editable": editable,
    }


@app.get(SECTION + "/workbook/checker.xlsx")
def workbook_checker(project_id: str, section_id: str) -> Response:
    """The Checker: the sheets with warnings, flagged rows highlighted with the reason as a note."""
    project = _get(project_id)
    section = _section(project, section_id)
    summary = section_workbook(project_id, section_id)
    data = checker.build(
        summary["issues"], lambda name: store().load_raw(project_id, section_id, name), section.review
    )
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{project.info.name} {section.name} checker").strip("_")
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'},
    )


class CellEdit(BaseModel):
    row: int  # Excel row, 1-based
    col: int  # column, 0-based
    value: str | float | None = None


class SheetEdits(BaseModel):
    edits: list[CellEdit]


def _value(v):
    if isinstance(v, str):
        t = v.strip()
        if not t:
            return None
        try:
            return float(t)
        except ValueError:
            return t
    return v


@app.put(SECTION + "/workbook/sheet")
def edit_workbook_sheet(project_id: str, section_id: str, name: str, body: SheetEdits) -> dict:
    """Change cells of a sheet as read; the sheet is cleaned and the workbook checked again, as if
    the corrected workbook had been uploaded."""
    section = _section(_unlocked(_get(project_id), section_id), section_id)
    wb, raw = _raw_sheet(project_id, section, name)
    if raw is None:
        raise HTTPException(
            409, "This workbook was uploaded before its rows were kept: upload it again to edit it."
        )
    rows = [list(r) for r in raw]
    for e in body.edits:
        if e.row < 1 or e.col < 0 or e.row > len(rows) + 1000 or e.col > 200:
            raise HTTPException(422, f"Row {e.row}, column {e.col + 1} is outside the sheet.")
        while len(rows) < e.row:
            rows.append([])
        r = rows[e.row - 1]
        while len(r) <= e.col:
            r.append(None)
        r[e.col] = _value(e.value)
    edited = edit_sheet(wb, name, rows)
    summary = store().workbook_summary(project_id, section_id) or {}
    filename = summary.get("file") or "workbook"
    if not filename.endswith("(edited)"):
        filename += " (edited)"
    store().save_workbook(project_id, section_id, filename, edited, replace=False)
    return section_workbook(project_id, section_id)


# --- Design ------------------------------------------------------------------------------


class DesignRequest(BaseModel):
    elements: list[str] | None = Field(None, description="The elements to design; empty: all of them.")
    budget_s: float | None = Field(
        None, gt=0, description="Start no element after this long; the rest come back in 'left'."
    )
    mode: Literal["detailed", "standard"] = Field(
        "detailed",
        description="Detailed: the full design (bars, cages, drawings, AdSec). Standard: a quicker "
        "overview, whether each element works, its utilisation and steel ratio.",
    )
    run: str | None = Field(
        None,
        pattern=r"^[0-9A-Za-z_-]{1,40}$",
        description="Which window runs this design, the same on each of its steps; another window "
        "asking to design the section meanwhile is told it is busy.",
    )
    changed_only: bool = Field(
        False,
        description="With no elements asked for: design only the elements whose inputs changed since "
        "their results (or that depend on one that changed: a beam or slab on the piles under it), "
        "and those not designed yet; the others keep their results. Nothing changed: nothing runs.",
    )


def _merge(
    old: dict | None, new: dict, handled: list[str], section: Section, names: list[str] | None = None
) -> dict:
    """The section's results with the elements just designed replacing their earlier results; the
    other elements keep theirs."""
    old = old or {}
    done, kept = set(handled), set(section.elements if names is None else names)
    out = {**old, **{k: v for k, v in new.items() if k not in ("designed", "left", "stopped", "mode")}}
    for kind in fresh.KINDS:
        earlier = [e for e in old.get(kind) or [] if e["element"] not in done]
        # Elements no longer in the section drop out (a sheet pile wall need not be one).
        earlier = [e for e in earlier if e["element"] in kept or kind == "sheet_pile_walls"]
        out[kind] = earlier + new.get(kind, [])
    multiplier = "Load multiplier sheets not in the workbook"
    out["skipped"] = [
        m for m in old.get("skipped") or [] if m.split(":")[0] not in done and not m.startswith(multiplier)
    ] + new.get("skipped", [])
    return out


@app.post(SECTION + "/design")
def design_section(project_id: str, section_id: str, body: DesignRequest | None = None) -> dict:
    """Design a section's elements (all, or the ones asked for); the others keep their results. The
    model is locked from here until it is unlocked to edit."""
    body = body or DesignRequest()
    project = _get(project_id)
    section = _section(project, section_id)
    only = None if body.elements is None else [n for n in body.elements if n]
    if only is None and body.changed_only:
        # Before the workbook is read: with nothing changed the results stand as they are, at once.
        only = _changed_elements(project_id, section_id, project, section, body.mode)
        if only == []:
            return _nothing_changed(project_id, section_id, project, section)
    workbook = _workbook(project_id, section)
    if workbook is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    deadline = time.monotonic() + body.budget_s if body.budget_s else None
    # The workbook as it was when the design started: one replaced meanwhile leaves these results
    # marked out of date rather than passing for the new one's.
    summary = store().workbook_summary(project_id, section_id)
    key = f"design-{project_id}-{section_id}"
    owner = _hold_section(key, body.run)
    try:
        new, results, now, every, handled = _design_step(
            project_id, section_id, project, section, workbook, summary, body, only, deadline, key
        )
    except BaseException:
        if owner is not None:
            owner.unlink(missing_ok=True)  # stopped or failed: the section is free again
        raise
    if owner is not None:
        if not new["left"] or new.get("stopped"):
            owner.unlink(missing_ok=True)  # done: the section is free again
        else:
            atomic.write_text(owner, json.dumps({"run": body.run, "at": time.time()}))
    if not section.locked:
        _lock_model(project_id, section_id)
    changed, stale = fresh.status(results, now, every, fresh.supports(section))
    return {
        **results,
        "workbook_changes": _workbook_changes(project_id, section_id, results),
        "changed": changed,
        "stale": stale,
        "designed": handled,
        "left": new["left"],
        "locked": True,
        **({"stopped": True} if new.get("stopped") else {}),
    }


def _workbook_changes(project_id: str, section_id: str, results: dict) -> dict | None:
    return changes.compare(store().load_before(project_id, section_id), results)


def _changed_elements(project_id, section_id, project, section, mode) -> list[str] | None:
    """The elements a design of only what changed takes (None: all). In Detailed, elements that are
    up to date but were designed in Standard are finished in Detailed as they are, not redesigned."""
    now = fresh.fingerprint(project, section, store().workbook_summary(project_id, section_id))
    results = store().load_results(project_id, section_id)
    only = fresh.to_redesign(results, now, fresh.names(project, section), fresh.supports(section))
    if only is not None and mode == "detailed":
        finish_in_detailed(project_id, section_id)
    return only


def _nothing_changed(project_id, section_id, project, section) -> dict:
    """The answer of a design of only what changed when nothing did: the results as they are, and
    the section locked again (unlocked and designed with no change: finished at once)."""
    if not section.locked:
        _lock_model(project_id, section_id)
    _, _, results = _results(project_id, section_id)
    return {
        **results,
        "workbook_changes": _workbook_changes(project_id, section_id, results),
        "designed": [],
        "left": [],
        "locked": True,
        "unchanged": True,
    }


def _design_step(project_id, section_id, project, section, workbook, summary, body, only, deadline, key):
    """One step of a design: the elements that fit in the time asked for, merged into the results."""
    with _Progress(key) as tell:
        with stop_mod.watching(tell.asked):
            new = run_section(
                project.design,
                section,
                workbook,
                tell,
                only=only,
                deadline=deadline,
                approach=project.approach,
                furniture_at=furniture_mod.positions_for(project, section),
                mode=body.mode,
            )
        tell.stoppable = False  # what was designed is kept, even if Stop comes now
        every = fresh.names(project, section)
        now = fresh.fingerprint(project, section, summary)
        handled = new["designed"]
        tell(0.97, "Saving")
        # Read, add to and save the results in one go: another design of this section (another
        # window) waits here, and each keeps the elements the other saved.
        with store().section_lock(project_id, section_id):
            if all(s.id != section_id for s in _get(project_id).sections):
                raise HTTPException(404, "The section was deleted while it was designed: no results kept.")
            old = store().load_results(project_id, section_id)
            if only is None and not new["left"] and not new.get("stopped"):
                old = None  # everything designed again: nothing earlier stays
            results = _merge(old, new, handled, section, every)
            # Slab or beam over each pile, L or straight bars, and the real top bar lengths and weights.
            apply_connections(results, section.clashes)
            spws = {e["element"] for e in results["sheet_pile_walls"]}
            earlier = (fresh._by_element(old, every) or {}) if old else {}
            results["element_inputs"] = {
                **{k: v for k, v in earlier.items() if k in every or k in spws},
                **fresh.element_inputs(now, every, handled, fresh.supports(section)),
            }
            results["inputs"] = now
            store().save_results(project_id, section_id, results)
    return new, results, now, every, handled


class FinishRequest(BaseModel):
    elements: list[str] | None = Field(None, description="The elements to finish; empty: every one.")


@app.post(SECTION + "/design/finish")
def finish_in_detailed(project_id: str, section_id: str, body: FinishRequest | None = None) -> dict:
    """Elements designed in Standard mode taken as Detailed without designing them again: a Standard
    design is the same run, so while nothing changed since (inputs, bars, workbook) their results
    stand and only the drawings, AdSec files and clash checks are opened to them. Out-of-date ones
    are left as they are and listed in ``redesign``."""
    body = body or FinishRequest()
    project = _get(project_id)
    section = _section(project, section_id)
    summary = store().workbook_summary(project_id, section_id)
    every = fresh.names(project, section)
    now = fresh.fingerprint(project, section, summary)
    with store().section_lock(project_id, section_id):
        results = store().load_results(project_id, section_id)
        if results is None:
            raise HTTPException(404, "This section has not been designed yet.")
        _, stale = fresh.status(results, now, every, fresh.supports(section))
        asked = None if not body.elements else set(body.elements)
        finished, redesign = [], []
        for kind in fresh.KINDS:
            for e in results.get(kind) or []:
                name = e.get("element")
                if not standard_mod.is_standard(e) or (asked is not None and name not in asked):
                    continue
                if name in stale:
                    if name not in redesign:
                        redesign.append(name)
                    continue
                standard_mod.unmark(e)
                if name not in finished:
                    finished.append(name)
        if finished:
            store().save_results(project_id, section_id, results)
    changed, stale = fresh.status(results, now, every, fresh.supports(section))
    return {**results, "changed": changed, "stale": stale, "finished": finished, "redesign": redesign}


DESIGN_HOLD_S = 120  # a design run silent for this long (window closed) no longer holds its section
BUSY = (
    "This section is being designed in another window or tab. Wait for it to finish, or press Stop "
    "there, then design again."
)


def _hold_section(key: str, run: str | None) -> Path | None:
    """Claim the section's design for window ``run`` (each step of a run claims it again). Another
    window's run that is still going holds it: 409. Returns the claim, None when no window was named."""
    if not run:
        return None
    owner = _progress_path(key).with_suffix(".owner")
    with atomic.locked(owner.with_suffix(".lock")):
        try:
            held = json.loads(owner.read_text("utf-8"))
        except (OSError, ValueError):
            held = {}
        progress = _progress_path(key)
        alive = max([held.get("at", 0)] + ([progress.stat().st_mtime] if progress.exists() else []))
        if held.get("run") not in (None, run) and time.time() - alive < DESIGN_HOLD_S:
            raise HTTPException(409, BUSY)
        atomic.write_text(owner, json.dumps({"run": run, "at": time.time()}))
    return owner


def _designing(key: str) -> bool:
    """Whether a design holds the section: a step under way, or a window's run between two steps,
    until it has been silent for DESIGN_HOLD_S (as ``_hold_section`` sees it)."""
    progress = _progress_path(key)
    owner = progress.with_suffix(".owner")
    try:
        at = [json.loads(owner.read_text("utf-8")).get("at", 0)]
    except (OSError, ValueError):
        at = []
    with contextlib.suppress(OSError):
        at.append(progress.stat().st_mtime)
    return bool(at) and time.time() - max(at) < DESIGN_HOLD_S


def _lock_model(project_id: str, section_id: str) -> None:
    """Lock the designed section, on the project as it is saved now: a page's edits saved while the
    design ran are kept, not overwritten by the copy the design started from."""
    with store().project_lock(project_id):
        project = _get(project_id)
        section = next((s for s in project.sections if s.id == section_id), None)
        if section is not None and not section.locked:
            section.locked = project.locked = True
            store().save(project)


# --- Design all sections on the server ---------------------------------------------------------
# With the runner on (runner.py, an Always-on task), "Design all sections" is left in a queue file
# and designed with no page open; the page only shows how it goes.


class DesignAllRequest(BaseModel):
    mode: Literal["detailed", "standard"] = "detailed"
    sections: list[str] | None = Field(None, description="Section ids, in order; empty: all of them.")
    changed_only: bool = Field(False, description="Design only what changed in each section.")


@app.get("/api/runner")
def runner_state() -> dict:
    return {"on": runner_mod.alive()}


@app.get("/api/projects/{project_id}/design-all")
def design_all_state(project_id: str) -> dict:
    _get(project_id)
    q = runner_mod.load(project_id)
    if q is None:
        raise HTTPException(404, "Nothing queued.")
    return {**q, "finished": runner_mod.finished(q), "runner_on": runner_mod.alive()}


@app.get("/api/projects/{project_id}/design-status")
def design_status(project_id: str) -> list[dict]:
    """Each section at a glance for the Design tab: designed or not, when, and what is out of date."""
    project = _get(project_id)
    kinds = (
        "piles",
        "combi_walls",
        "beams",
        "slabs",
        "sheet_pile_walls",
        "diaphragm_walls",
        "approach_slabs",
    )
    out = []
    for section in project.sections:
        row = {
            "id": section.id,
            "name": section.name,
            "elements": len(section.elements),
            "locked": section.locked,
        }
        results = store().load_results(project_id, section.id)
        if results is None:
            out.append({**row, "designed": False})
            continue
        summary = store().workbook_summary(project_id, section.id)
        status = fresh.with_status(project, section, results, summary)
        out.append(
            {
                **row,
                "designed": True,
                "run_at": results.get("run_at"),
                "stale": status["stale"],
                "designed_elements": sum(len(results.get(k) or []) for k in kinds),
            }
        )
    return out


@app.post("/api/projects/{project_id}/design-all")
def design_all(project_id: str, body: DesignAllRequest | None = None) -> dict:
    """Queue every section (or the ones given) for the runner to design one after another."""
    body = body or DesignAllRequest()
    project = _get(project_id)
    if not runner_mod.alive():
        raise HTTPException(503, "The background runner is off.")
    ids = body.sections or [s.id for s in project.sections]
    sections = [(s.id, s.name) for i in ids for s in project.sections if s.id == i]
    with runner_mod.lock(project_id):
        if not runner_mod.finished(runner_mod.load(project_id)):
            raise HTTPException(409, "This project's sections are already queued. Stop that first.")
        q = runner_mod.new_queue(project_id, sections, body.mode, body.changed_only)
        runner_mod.save(q)
    return {**q, "finished": runner_mod.finished(q), "runner_on": True}


@app.post("/api/projects/{project_id}/design-all/stop")
def design_all_stop(project_id: str) -> dict:
    """Stop the queue: the section under way stops at its next element, the others do not start."""
    _get(project_id)
    with runner_mod.lock(project_id):
        q = runner_mod.load(project_id)
        if q is None or runner_mod.finished(q):
            raise HTTPException(404, "Nothing running.")
        q["stop"] = True
        for s in q["sections"]:
            if s["state"] == "waiting":
                s.update(state="stopped", note="Not started")
            elif s["state"] == "running":
                path = _progress_path(f"design-{project_id}-{s['id']}")
                if path.exists():
                    path.with_suffix(".stop").touch()
        runner_mod.save(q)
    return {**q, "finished": runner_mod.finished(q), "runner_on": runner_mod.alive()}


def _results(project_id: str, section_id: str) -> tuple[Project, Section, dict]:
    """A designed section's results, with what changed in its inputs since the design."""
    project = _get(project_id)
    section = _section(project, section_id)
    results = store().load_results(project_id, section_id)
    if results is None:
        raise HTTPException(404, "This section has not been designed yet.")
    summary = store().workbook_summary(project_id, section_id)
    return project, section, fresh.with_status(project, section, results, summary)


@app.get(SECTION + "/design")
def section_results(project_id: str, section_id: str) -> dict:
    results = _results(project_id, section_id)[2]
    return {**results, "workbook_changes": _workbook_changes(project_id, section_id, results)}


def _picked(section: Section, results: dict, elements: str | None) -> tuple[Section, dict, str]:
    """Only the elements picked for an export (comma list; empty = all), with a file name suffix."""
    names = [n.strip() for n in (elements or "").split(",") if n.strip()]
    if not names:
        return section, results, ""
    unknown = [n for n in names if n not in section.elements and n != fresh.APPROACH]
    if unknown:
        raise HTTPException(404, f"No element named {', '.join(unknown)} in {section.name}.")
    keep = set(names)
    out = {
        k: [x for x in v if not (isinstance(x, dict) and "element" in x) or x["element"] in keep]
        if isinstance(v, list)
        else v
        for k, v in results.items()
    }
    if isinstance(results.get("element_inputs"), dict):
        out["element_inputs"] = {n: v for n, v in results["element_inputs"].items() if n in keep}
    picked = section.model_copy(update={"elements": {n: e for n, e in section.elements.items() if n in keep}})
    return picked, out, " " + " ".join(names) if len(names) <= 3 else f" {len(names)} elements"


_BARS = ("piles", "combi_walls", "diaphragm_walls", "beams", "slabs")


def _detailed(results: dict, what: str) -> dict:
    """The results of the elements designed in Detailed mode only, for what needs their bars
    (drawings, cages, AdSec, clashes); nothing but Standard designs: a 409 saying so."""
    out, left = standard_mod.detailed_only(results, _BARS)
    if left and not any(out.get(k) for k in _BARS):
        raise HTTPException(
            409,
            f"{what} need a Detailed design. {', '.join(left)} "
            f"{'was' if len(left) == 1 else 'were'} designed in Standard mode (an overview, without the "
            "bar layout): design them in Detailed mode first.",
        )
    return out


def _file_name(*parts: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", " ".join(parts)).strip("_") or "project"


@app.get(SECTION + "/design/cages.json")
def pile_cage_export(project_id: str, section_id: str, elements: str | None = None) -> JSONResponse:
    """Bar runs of every designed pile and combi wall infill of a section, for a Revit / Dynamo script."""
    project = _get(project_id)
    section = _section(project, section_id)
    results = store().load_results(project_id, section_id)
    if results is None:
        raise HTTPException(404, "This section has not been designed yet.")
    piles = bool(results.get("piles"))  # the section's, whatever is picked (a deck's shear check)
    _, results, suffix = _picked(section, results, elements)
    results = _detailed(results, "Bars for Revit")
    name = _file_name(project.info.name, section.name + suffix)
    return JSONResponse(
        pile_cages(
            project.info.name,
            results,
            section=section.name,
            clashes=section.clashes,
            piles_in_section=piles,
            raise_m=section.drawings_raise,  # the levels as issued (the design's stay the model's)
        ),
        headers={"Content-Disposition": f'attachment; filename="{name}-cages.json"'},
    )


def _drawings(
    project_id: str, section_id: str, element: list[str] | None, elements: str | None = None
) -> tuple[str, dict]:
    project = _get(project_id)
    section = _section(project, section_id)
    results = store().load_results(project_id, section_id)
    if results is None:
        raise HTTPException(404, "This section has not been designed yet.")
    # ?element=A&element=B (the drawings thread's form) and ?elements=A,B (every export) both pick.
    picked = ",".join([e for e in element or [] if e] + ([elements] if elements else []))
    whole = results
    piles = bool(whole.get("piles"))  # the section's, whatever is picked (a deck's shear check)
    _, results, suffix = _picked(section, results, picked)
    results = _detailed(results, "Drawings")
    # Drawn from the whole section (a beam's elevation shows the piles under it), then only the picked
    # elements' views kept (the section's pile layout plan is left out of a pick).
    names = [n.strip() for n in picked.split(",") if n.strip()] if suffix else None
    data = drawings.drawings(
        project.info.name,
        _detailed(whole, "Drawings") if names else results,
        project.drawings,
        section.name,
        names,
        clashes=section.clashes,
        piles_in_section=piles,
        raise_m=section.drawings_raise,  # the levels as issued (the design's stay the model's)
    )
    furn = _furniture_saved(project_id, section_id) if not suffix else None
    if furn and furn.get("use", True):
        data["views"] += furniture_report.views(furn)
        data["layers"] = {**furniture_report.LAYERS, **data["layers"]}
    if not data["views"]:
        raise HTTPException(
            404,
            "Nothing to draw: no designed pile, combi wall, diaphragm wall, beam or slab"
            + (" among the picked elements." if suffix else "."),
        )
    # The issue sheets (PDF, the DXF's sheet layout; in the .crm for placing the views on Revit sheets).
    levels = [(w.name, w.level) for w in section.site.water_levels]
    like = None
    if suffix:
        # Some elements: on the sheets the whole set has them on, so a sheet number is always one sheet.
        every, _ = standard_mod.detailed_only(whole, _BARS)
        full = drawings.drawings(
            project.info.name,
            every,
            project.drawings,
            section.name,
            None,
            clashes=section.clashes,
            piles_in_section=piles,
            raise_m=section.drawings_raise,
        )
        like = sheets.compose(
            full, project.info, project.drawings, section.name, levels, sheets.kinds_of(every)
        )
    data["sheets"] = sheets.compose(
        data, project.info, project.drawings, section.name, levels, sheets.kinds_of(results), like
    )
    name = drawings.safe_name(" ".join(x for x in (project.info.name, section.name + suffix) if x)).replace(
        " ", "_"
    )
    return name, data


@app.get(SECTION + "/design/drawings.crm")
@app.get(SECTION + "/design/drawings.json")  # the name before .crm
def drawings_for_revit(
    project_id: str,
    section_id: str,
    element: Annotated[list[str] | None, Query()] = None,
    elements: str | None = None,
) -> JSONResponse:
    """Reinforcement drawings as 2D lines (triton.drawings/1, JSON in a .crm file), for the Revit add-in."""
    name, data = _drawings(project_id, section_id, element, elements)
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="{name}-drawings.crm"'})


@app.get(SECTION + "/design/drawings.dxf")
def drawings_for_autocad(
    project_id: str,
    section_id: str,
    element: Annotated[list[str] | None, Query()] = None,
    elements: str | None = None,
    layout: Literal["sheets", "model"] = "sheets",
) -> Response:
    """The same drawings as an AutoCAD DXF, one layer per bar size: the issue sheets side by side in
    paper mm (1 unit = 1 mm on the sheet), or with ?layout=model each view 1:1 in mm as before."""
    name, data = _drawings(project_id, section_id, element, elements)
    return Response(
        dxf.to_dxf(data, layout=layout),
        media_type="application/dxf",
        headers={
            "Content-Disposition": f'attachment; filename="{name}{"-model" if layout == "model" else ""}.dxf"'
        },
    )


@app.get(SECTION + "/design/drawings.pdf")
def drawings_as_pdf(
    project_id: str,
    section_id: str,
    element: Annotated[list[str] | None, Query()] = None,
    elements: str | None = None,
) -> Response:
    """The drawings on issue sheets (frame and title column, views at their scales), a PDF page each."""
    name, data = _drawings(project_id, section_id, element, elements)
    return Response(
        pdfsheets.to_pdf(data),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}-drawings.pdf"'},
    )


@app.get("/api/revit/triton-drawings.dyn")
def revit_dynamo_graph(engine: str = "CPython3") -> Response:
    """The Dynamo graph that draws a drawings file in Revit (download once)."""
    if engine not in revit.ENGINES:
        raise HTTPException(400, f"engine must be one of {', '.join(revit.ENGINES)}")
    suffix = "" if engine == "CPython3" else "-ironpython"
    return Response(
        revit.dynamo_graph(engine),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="Triton-drawings{suffix}.dyn"'},
    )


@app.get("/api/revit/triton-draw-bars.txt")
def revit_devkit_code() -> Response:
    """C# statements to paste into a DevKit code runner in Revit: picks a .crm file and draws it."""
    return Response(
        revit.devkit_code(),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="TritonDrawBars.txt"'},
    )


@app.get("/api/revit/triton-addin.zip")
def revit_addin() -> Response:
    """The Revit add-in (C# source, build once in Visual Studio): a Triton button that draws the file."""
    return Response(
        revit.addin_zip(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="TritonDrawings-addin.zip"'},
    )


@app.get("/api/revit/triton_revit.py")
def revit_script() -> Response:
    """The same script as a plain Python file, for pyRevit or RevitPythonShell."""
    return Response(
        revit.script(),
        media_type="text/x-python",
        headers={"Content-Disposition": 'attachment; filename="triton_revit.py"'},
    )


@app.get(SECTION + "/design/governing.xlsx")
def governing_sets_export(project_id: str, section_id: str, elements: str | None = None) -> Response:
    """Governing sets for AdSec: 7 QP + 7 ULS per concrete station, 10 ULS rows per steel element."""
    project = _get(project_id)
    section = _section(project, section_id)
    results = store().load_results(project_id, section_id)
    if results is None:
        raise HTTPException(404, "This section has not been designed yet.")
    _, results, suffix = _picked(section, results, elements)
    results = _detailed(results, "Governing sets for AdSec")
    name = _file_name(project.info.name, section.name + suffix)
    return Response(
        governing_workbook(project.info.name, section.name, results),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}-governing-sets.xlsx"'},
    )


@app.get(SECTION + "/design/adsec.zip")
def adsec_export(project_id: str, section_id: str, elements: str | None = None) -> Response:
    """AdSec 8.3 files (.ads): pile and combi infill parts, diaphragm wall zones, beams and slab strips,
    with QP and ULS loads."""
    project = _get(project_id)
    section = _section(project, section_id)
    results = store().load_results(project_id, section_id)
    if results is None:
        raise HTTPException(404, "This section has not been designed yet.")
    section, results, suffix = _picked(section, results, elements)
    results = _detailed(results, "AdSec files")
    d = project.design
    info = {}
    for name, e in section.elements.items():
        if isinstance(e, PileInput):
            p = with_project_grades(e, d.materials, d.durability)
            info[name] = {"diameter": p.diameter, "concrete": p.concrete, "cover": p.cover}
        elif isinstance(e, CombiWallInput):
            w = with_project_grades(e, d.materials, d.durability)
            info[f"{name} infill"] = {
                "diameter": w.tube_diameter - 2 * w.tube_thickness,
                "concrete": w.concrete,
                "cover": w.cover,
            }
    files = adsec.section_files(project.info.name, section.name, results, info, d.reinforcement.grade)
    if not files:
        raise HTTPException(
            404,
            "Nothing designed "
            + ("among the picked elements" if suffix else "in this section")
            + " has AdSec files.",
        )
    name = _file_name(project.info.name, section.name + suffix)
    return Response(
        adsec.zip_files(files),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}-adsec.zip"'},
    )


@app.get("/api/projects/{project_id}/costing")
def project_costing(project_id: str) -> dict:
    """Quantities and cost of every designed section along its berth, for the Costing tab."""
    project = _get(project_id)
    results = {}
    for s in project.sections:
        res = store().load_results(project_id, s.id)
        if res is not None:
            res = fresh.with_status(project, s, res, store().workbook_summary(project_id, s.id))
        results[s.id] = res
    counts = {
        s.id: furniture_mod.counts_for_costing(_furniture_saved(project_id, s.id)) for s in project.sections
    }
    return cost_project(project, results, counts)


class TrialRequest(BaseModel):
    element: str
    sizes: list[dict[str, float | None]] = Field(
        default_factory=list,
        description="Sizes in mm: thickness (slab), diameter (pile), width and depth (beam).",
    )
    budget_s: float | None = Field(
        None, gt=0, description="Start no trial after this long; the rest come back in 'left'."
    )


class TrialPick(BaseModel):
    element: str
    size: dict[str, float | None]


def _trial_element(section: Section, name: str):
    element = section.elements.get(name)
    if element is None or trials.kind_of(element) is None:
        raise HTTPException(404, f"{name} is not a slab, beam or pile of this section.")
    return element


def _trial_sizes(element, sizes: list[dict]) -> list[dict[str, float]]:
    try:
        out = [trials.clean_size(element, s) for s in sizes]
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    unique = {trials.size_key(s): s for s in out}
    if not unique:
        raise HTTPException(422, "List at least one size to try.")
    if len(unique) > 12:
        raise HTTPException(422, "Try at most 12 sizes at a time.")
    return list(unique.values())


@app.get(SECTION + "/trials")
def section_trials(project_id: str, section_id: str) -> dict:
    """The Comparisons tab: each slab, beam and pile with the sizes to try and the trials run so far."""
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    summary = store().workbook_summary(project_id, section_id)
    return trials.view(project, section, summary, store().load_results(project_id, section_id), d)


@app.post(SECTION + "/trials")
def run_trials(project_id: str, section_id: str, body: TrialRequest) -> dict:
    """Design an element at each size asked for (the ones not designed yet from the same inputs). The
    section and its results do not change."""
    project = _get(project_id)
    section = _section(project, section_id)
    element = _trial_element(section, body.element)
    sizes = _trial_sizes(element, body.sizes)
    workbook = _workbook(project_id, section)
    if workbook is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    deadline = time.monotonic() + body.budget_s if body.budget_s else None
    d = store()._dir(project_id, section_id)
    summary = store().workbook_summary(project_id, section_id)
    with _Progress(f"trials-{project_id}-{section_id}") as tell:
        done = trials.run(project, section, workbook, summary, d, body.element, sizes, deadline, tell)
    view = trials.view(project, section, summary, store().load_results(project_id, section_id), d)
    return {**view, "done": done["done"], "left": done["left"]}


@app.post(SECTION + "/trials/use")
def use_trial(project_id: str, section_id: str, body: TrialPick) -> dict:
    """Give the element the trial's size and take the trial's design as its result. The bars set by
    hand for its old size go, as the trial picked its own."""
    with store().project_lock(project_id), store().section_lock(project_id, section_id):
        return _use_trial(project_id, section_id, body)


def _use_trial(project_id: str, section_id: str, body: TrialPick) -> dict:
    project = _get(project_id)
    section = _section(project, section_id)
    element = _trial_element(section, body.element)
    size = _trial_sizes(element, [body.size])[0]
    summary = store().workbook_summary(project_id, section_id)
    d = store()._dir(project_id, section_id)
    trial = trials.trial_section(section, body.element, size)
    key = trials.run_key(project, trial, body.element, summary)
    design = trials.load_design(d, key)
    if design is None:
        raise HTTPException(409, "Run this trial again first: its inputs changed since it ran.")
    return _take_design(project_id, section_id, project, trial, body.element, design, summary)


def _take_design(
    project_id: str,
    section_id: str,
    project: Project,
    trial: Section,
    name: str,
    design: dict,
    summary: dict | None,
) -> dict:
    """Save the section with an element as a comparison designed it, and that design as its result."""
    project.sections = [trial if s.id == section_id else s for s in project.sections]
    kind = trials.kind_of(trial.elements[name])
    old = store().load_results(project_id, section_id)
    # A corner berth's parts go back as they were designed, each with its own bars.
    designs = [part for _, part in part_designs(design)]
    results = _merge(old, {kind: designs}, [name], trial, fresh.names(project, trial))
    now = fresh.fingerprint(project, trial, summary)
    earlier = (fresh._by_element(old, fresh.names(project, trial)) or {}) if old else {}
    results["element_inputs"] = {
        **earlier,
        **fresh.element_inputs(now, fresh.names(project, trial), [name], fresh.supports(trial)),
    }
    results["inputs"] = now
    if not results.get("run_at"):
        results["run_at"] = design.get("run_at") or _now()
    store().save_results(project_id, section_id, results)
    trial.locked = project.locked = True
    saved = store().save(project)
    # Elements designed with this one's size: piles carry the beams and the slab (supports, punching),
    # the beams and the slab frame into each other.
    others = {"piles": ("beams", "slabs"), "beams": ("slabs",), "slabs": ("beams",)}[kind]
    affected = [
        n
        for n, e in trial.elements.items()
        if n != name
        and trials.kind_of(e) in others
        and any(r["element"] == n for r in results.get(trials.kind_of(e)) or [])
    ]
    return {"project": saved, "affected": affected}


class ScenarioRequest(BaseModel):
    variants: list[dict] = Field(
        default_factory=list, description="Changes to try on every element, e.g. {crack_width_limit: 0.3}."
    )
    budget_s: float | None = Field(
        None, gt=0, description="Start no element after this long; what is left comes back in 'left'."
    )


def _scenarios(project_id: str, section_id: str, which: str) -> dict:
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    summary = store().workbook_summary(project_id, section_id)
    results = store().load_results(project_id, section_id)
    out = trials.scenarios_view(project, section, summary, results, d, which)
    if which == "ve":
        out["ideas"] = trials.ideas(section, results, project.approach)
    return out


def _run_scenarios(project_id: str, section_id: str, body: ScenarioRequest, which: str) -> dict:
    project = _get(project_id)
    section = _section(project, section_id)
    try:
        variants = [trials.clean_variant(v, section) for v in body.variants]
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if len({trials.variant_key(v) for v in variants if trials.change_of(v)}) > 12:
        raise HTTPException(422, "Try at most 12 changes at a time.")
    workbook = _workbook(project_id, section)
    if workbook is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    deadline = time.monotonic() + body.budget_s if body.budget_s else None
    d = store()._dir(project_id, section_id)
    summary = store().workbook_summary(project_id, section_id)
    with _Progress(f"trials-{project_id}-{section_id}") as tell:
        done = trials.run_scenarios(project, section, workbook, summary, d, variants, deadline, tell, which)
    return {**_scenarios(project_id, section_id, which), **done}


@app.get(SECTION + "/scenarios")
def section_scenarios(project_id: str, section_id: str) -> dict:
    """The whole section designed with a change on every element, against the section as set."""
    return _scenarios(project_id, section_id, "scenarios")


@app.post(SECTION + "/scenarios")
def run_scenarios(project_id: str, section_id: str, body: ScenarioRequest) -> dict:
    """Design every element for the section as set and for each variant, in steps. The section and its
    results do not change."""
    return _run_scenarios(project_id, section_id, body, "scenarios")


@app.get(SECTION + "/value-engineering")
def value_engineering(project_id: str, section_id: str) -> dict:
    """The value engineering ideas Triton can cost for this section, and the mixes run so far."""
    return _scenarios(project_id, section_id, "ve")


@app.post(SECTION + "/value-engineering")
def run_value_engineering(project_id: str, section_id: str, body: ScenarioRequest) -> dict:
    """Design the whole section for each idea or mix of ideas, in steps, and cost it against the
    section as set. The section and its results do not change."""
    return _run_scenarios(project_id, section_id, body, "ve")


class MatrixRequest(BaseModel):
    spec: dict | None = Field(
        None,
        description="The deck and the lists to combine: thickness, crack_width_limit, peaks, decks "
        "([{type: solid}, {type: voided, diameter, spacing}]). Empty: the matrix saved last.",
    )
    budget_s: float | None = Field(
        None, gt=0, description="Start no element after this long; what is left comes back in 'left'."
    )
    view: bool = Field(True, description="Send the table back with each step (false: only at the end).")


def _matrix(project_id: str, section_id: str) -> dict:
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    summary = store().workbook_summary(project_id, section_id)
    return matrix.view(project, section, summary, store().load_results(project_id, section_id), d)


@app.get(SECTION + "/matrix")
def section_matrix(project_id: str, section_id: str) -> dict:
    """A deck's option matrix (thicknesses x crack width limits x pile-face methods x deck types) and
    each combination designed so far."""
    return _matrix(project_id, section_id)


@app.post(SECTION + "/matrix")
def run_matrix(project_id: str, section_id: str, body: MatrixRequest) -> dict:
    """Save the matrix and design every combination with the whole section, in steps. The section and
    its results do not change."""
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    try:
        spec = matrix.clean_spec(
            body.spec or matrix.load_spec(d) or matrix.default_spec(section) or {},
            section,
            project.design.reinforcement.slab_spacings,
        )
        variants = matrix.variants(spec, section)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    matrix.save_spec(d, spec)
    workbook = _workbook(project_id, section)
    if workbook is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    deadline = time.monotonic() + body.budget_s if body.budget_s else None
    summary = store().workbook_summary(project_id, section_id)
    with _Progress(f"trials-{project_id}-{section_id}") as tell:
        done = trials.run_scenarios(
            project, section, workbook, summary, d, variants, deadline, tell, "matrix"
        )
    if done["left"] and not body.view:
        return done  # still designing: the page asks for the table once all are done (or stopped)
    return {**_matrix(project_id, section_id), **done}


@app.get(SECTION + "/matrix/design/{key}")
def matrix_design(project_id: str, section_id: str, key: str) -> dict:
    """One option's deck design, for its bar figures."""
    _section(_get(project_id), section_id)
    design = matrix.design_of(store()._dir(project_id, section_id), key)
    if design is None:
        raise HTTPException(404, "That option is not designed (or its inputs changed): design it again.")
    return design


class MatrixPick(BaseModel):
    key: str = Field(description="The option to take, as the matrix lists it.")


@app.post(SECTION + "/matrix/use")
def use_matrix_option(project_id: str, section_id: str, body: MatrixPick) -> dict:
    """Give the deck an option's thickness, crack width limits, pile faces, voids, mesh and punching
    design, and take the option's deck as its result. The other elements stay as they are."""
    with store().project_lock(project_id), store().section_lock(project_id, section_id):
        project = _get(project_id)
        section = _section(project, section_id)
        d = store()._dir(project_id, section_id)
        summary = store().workbook_summary(project_id, section_id)
        data = trials.load_scenarios(d, "matrix")
        name = (data.get("spec") or {}).get("element")
        variant = next((v for v in data.get("variants") or [] if trials.variant_key(v) == body.key), None)
        if variant is None or not isinstance(section.elements.get(name), SlabInput):
            raise HTTPException(404, "That option is not in the matrix any more.")
        key = trials.scenario_key(
            trials.variant_project(project, variant), trials.variant_section(section, variant), name, summary
        )
        design = trials.load_design(d, key)
        if design is None:
            raise HTTPException(409, "Design this option again first: its inputs changed since it ran.")
        before = trials.size_of(section.elements[name])
        trial = matrix.use_section(section, variant, name)
        out = _take_design(project_id, section_id, project, trial, name, design, summary)
        if trials.size_of(trial.elements[name]) == before:
            out["affected"] = []  # the beams see the deck's size only
        return {**out, "element": name}


@app.get(SECTION + "/matrix/report.{fmt}")
def matrix_report(project_id: str, section_id: str, fmt: str, keys: str | None = None) -> Response:
    """The options compared, as Word, PDF or Excel: the summary, then each option's bars (figures as in
    the design), governing sections, shear and punching. ``keys``: the options to put in (all)."""
    if fmt not in RENDERERS:
        raise HTTPException(404, "Reports are Word (.docx), PDF (.pdf) or Excel (.xlsx).")
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    v = _matrix(project_id, section_id)
    wanted = set(keys.split(",")) if keys else None
    designs = {}
    for o in v["options"]:
        if o.get("design_key") and not o.get("base") and (wanted is None or o["key"] in wanted):
            designs[o["key"]] = matrix.design_of(d, o["design_key"])
    if not designs:
        raise HTTPException(409, "Design the options first.")
    rep = build_matrix_report(project, section, v, designs)
    name = _file_name(project.info.name, section.name, "deck options")
    render, media = RENDERERS[fmt]
    return Response(
        render(rep),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'},
    )


@app.get(SECTION + "/comparisons/report.{fmt}")
def comparisons_report(
    project_id: str, section_id: str, fmt: str, what: str, element: str | None = None
) -> Response:
    """The Comparisons tab's own export (not part of the design report), as Word, PDF or Excel:
    ``what`` = element (one element's sizes, with ``element``), all (a change on every element) or ve
    (Value engineering). The deck option matrix has its own, with its figures."""
    if fmt not in RENDERERS:
        raise HTTPException(404, "Reports are Word (.docx), PDF (.pdf) or Excel (.xlsx).")
    project = _get(project_id)
    section = _section(project, section_id)
    if what == "element":
        d = store()._dir(project_id, section_id)
        summary = store().workbook_summary(project_id, section_id)
        view = trials.view(project, section, summary, store().load_results(project_id, section_id), d)
        if not any(e["element"] == element for e in view["elements"]):
            raise HTTPException(404, f"No trials for {element}.")
        rep = build_trials_report(project, section, view, element)
        name = _file_name(project.info.name, section.name, element or "", "sizes")
    elif what in ("all", "ve"):
        which = "ve" if what == "ve" else "scenarios"
        view = _scenarios(project_id, section_id, which)
        title = "Value engineering: ideas costed" if which == "ve" else "All elements: changes compared"
        rep = build_scenarios_report(project, section, view, title)
        name = _file_name(
            project.info.name, section.name, "value engineering" if which == "ve" else "comparisons"
        )
    else:
        raise HTTPException(422, "what is element, all or ve.")
    render, media = RENDERERS[fmt]
    return Response(
        render(rep),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'},
    )


class MovedRun(BaseModel):
    budget_s: float | None = Field(
        None, gt=0, description="Start no step after this long; what is left comes back in 'left'."
    )


def _moved_view(project_id: str, section_id: str, workbook: ImportResult | None = None) -> dict:
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    summary = store().workbook_summary(project_id, section_id)
    results = store().load_results(project_id, section_id)
    if workbook is None:
        workbook = _moved_workbook_positions(project_id, section, summary)
    return moved_piles.view(project, section, workbook, summary, results, d)


def _moved_workbook_positions(project_id: str, section: Section, summary: dict | None) -> ImportResult | None:
    """The workbook, read once per upload for the pile positions the tab picks from."""
    key = (project_id, section.id, (summary or {}).get("version"), (summary or {}).get("uploaded_at"))
    if _MOVED_WB.get("key") != key:
        _MOVED_WB.clear()
        _MOVED_WB.update(key=key, workbook=_workbook(project_id, section))
    return _MOVED_WB.get("workbook")


_MOVED_WB: dict = {}


@app.get(SECTION + "/moved-piles")
def moved_piles_view(project_id: str, section_id: str) -> dict:
    """The Moved piles tab: each scenario, the change it makes in the pile loads and the deck, and every
    pile, combi wall, beam and slab checked with the bars as designed."""
    return _moved_view(project_id, section_id)


@app.put(SECTION + "/moved-piles/{scenario_id}")
def save_moved_scenario(
    project_id: str, section_id: str, scenario_id: str, body: moved_piles.Scenario
) -> dict:
    """Keep a scenario (its piles, how far they move, the pile head stiffness). It never changes the
    section or its results, so it can be edited while the model is locked."""
    project = _get(project_id)
    section = _section(project, section_id)
    if body.id != scenario_id:
        raise HTTPException(400, "Scenario id in the body does not match the URL.")
    for m in body.moves:
        if not isinstance(section.elements.get(m.element), PileInput):
            raise HTTPException(422, f"{m.element} is not a pile element of this section.")
    moved_piles.put_scenario(store()._dir(project_id, section_id), body)
    return _moved_view(project_id, section_id)


@app.delete(SECTION + "/moved-piles/{scenario_id}")
def delete_moved_scenario(project_id: str, section_id: str, scenario_id: str) -> dict:
    project = _get(project_id)
    _section(project, section_id)
    moved_piles.delete_scenario(store()._dir(project_id, section_id), scenario_id)
    return _moved_view(project_id, section_id)


@app.post(SECTION + "/moved-piles/{scenario_id}/run")
def run_moved_scenario(project_id: str, section_id: str, scenario_id: str, body: MovedRun) -> dict:
    """Check the section with the scenario's piles moved, in steps: every element with the bars as
    designed, then the ones that fail designed afresh. The section and its results do not change."""
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    scenario = next((s for s in moved_piles.scenarios(d) if s.id == scenario_id), None)
    if scenario is None:
        raise HTTPException(404, "Scenario not found.")
    summary = store().workbook_summary(project_id, section_id)
    workbook = _moved_workbook_positions(project_id, section, summary)
    if workbook is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    results = store().load_results(project_id, section_id)
    deadline = time.monotonic() + body.budget_s if body.budget_s else None
    with _Progress(f"moved-{project_id}-{section_id}") as tell:
        done = moved_piles.run(project, section, workbook, summary, results, d, scenario, deadline, tell)
    return {**_moved_view(project_id, section_id, workbook), **done}


@app.get(SECTION + "/design/report.{fmt}")
def design_report(
    project_id: str, section_id: str, fmt: str, detail: str = "summary", elements: str | None = None
) -> Response:
    """The calculation report of a designed section: summary or detailed, as Word, PDF or Excel."""
    if fmt not in RENDERERS:
        raise HTTPException(404, "Reports are Word (.docx), PDF (.pdf) or Excel (.xlsx).")
    if detail not in ("summary", "detailed"):
        raise HTTPException(422, "detail is 'summary' or 'detailed'.")
    project, section, results = _results(project_id, section_id)
    section, results, suffix = _picked(section, results, elements)
    wb = _workbook(project_id, section)
    if wb is not None:
        results = {**results, "deflections": _deflections(project, section, wb, results)}
    rep = build_report(project, section, results, detail)
    name = _file_name(project.info.name, section.name + suffix, detail)
    render, media = RENDERERS[fmt]
    return Response(
        render(rep),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'},
    )


@app.get(SECTION + "/deflections")
def section_deflections(project_id: str, section_id: str) -> dict:
    """Displacements estimated from the straining actions (no Plaxis displacement run), with the
    section's settings for them. Worked out from the stored workbook each time, so they never make
    the design out of date; the cracked stiffness uses the designed pile cages where there are some."""
    project = _get(project_id)
    section = _section(project, section_id)
    wb = _workbook(project_id, section)
    if wb is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    return _deflections(project, section, wb, store().load_results(project_id, section_id))


@app.get(SECTION + "/deformed")
def section_deformed(project_id: str, section_id: str, combination: str = "") -> dict:
    """The whole structure's deformed shape for one combination (triton/deformed.py): the Design tab's
    displacement estimate for every pile, king pile, wall strip and deck strip. Never a design input.
    Kept once worked out, until the inputs, the workbook or the design change."""
    project = _get(project_id)
    section = _section(project, section_id)
    key = views.key(_view_parts(project, section), _results_stat(project_id, section_id), combination.strip())
    name = "deformed-" + views.key(combination.strip().lower())
    d = store()._dir(project_id, section_id)
    kept = views.get(d, name, key)
    if kept is not None:
        return kept
    wb = _workbook(project_id, section)
    if wb is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    combos = deformed.combinations(section, wb)
    if not combos:
        raise HTTPException(409, "The workbook has no moments to work the displacements out from.")
    pick = next((c for c in combos if c.lower() == combination.strip().lower()), None)
    if pick is None:
        wanted = section.deflection.combination.strip().lower()
        qp = [c for c in combos if combination_type(c) is CombinationType.SLS_QP]
        pick = next((c for c in combos if c.lower() == wanted), None) or (qp[0] if qp else combos[0])
    out = deformed.shapes(
        project.design,
        section,
        wb,
        pick,
        store().load_results(project_id, section_id),
        _phases(project, section),
    )
    out = {**out, "combinations": combos}
    views.put(d, name, key, out)
    return out


# --- Clashes -------------------------------------------------------------------------------------------

_CLASHES: dict[tuple, Clashes] = {}


def _view_parts(project: Project, section: Section, *, site: bool = False) -> list:
    """What the kept tab data depends on (triton/views.py): this code, the project's settings, this
    section's inputs (its 3D switches only when ``site``) and the workbook."""
    summary = store().workbook_summary(project.id, section.id) or {}
    # The drawings' raise ("Drawings raised by") changes none of the tabs' data (the drawings are not kept).
    own = {"locked"} if site else {"locked", "site", "existing", "sequence", "drawings_raise"}
    return [
        _CODE,
        project.model_dump(mode="json", exclude={"updated_at", "created_at", "locked", "sections"}),
        section.model_dump(mode="json", exclude=own),
        summary.get("version"),
        summary.get("uploaded_at"),
    ]


def _results_stat(project_id: str, section_id: str) -> str:
    return views.stat(store()._dir(project_id, section_id) / "results.json")


def _clash_keys(project: Project, section: Section) -> tuple[str, str]:
    """The key of the heads and bars (the design, the design settings and the clash rule; what-ifs
    and choices do not count), and of the Clashes tab's answer (with them)."""
    parts = _view_parts(project, section)
    parts[2] = {k: v for k, v in parts[2].items() if k != "clashes"}
    rule = section.clashes.model_dump(mode="json", exclude={"whatifs", "choices"})
    heads = views.key(
        parts,
        rule,
        section.site.model_dump(mode="json", include={"water_levels"}),
        _results_stat(project.id, section.id),
    )
    return heads, views.key(heads, section.clashes.model_dump(mode="json", include={"whatifs", "choices"}))


def _clashes(
    project_id: str, section_id: str, tell: Callable[[float, str], None] | None = None
) -> tuple[Project, Section, Clashes]:
    """The section's pile heads and bars round them, kept while the design, the design settings and the
    clash rule stay the same: in this worker, and in the section's views folder for the others."""
    project, section, results = _results(project_id, section_id)
    results = _detailed(results, "Clash checks")
    k = (project_id, section_id, _clash_keys(project, section)[0])
    c = _CLASHES.get(k)
    if c is None:
        for old in [x for x in _CLASHES if x[:2] == (project_id, section_id)]:
            del _CLASHES[old]
        d = store()._dir(project_id, section_id)
        c = views.get_object(d, "clashes-heads", k[2])
        if c is None:
            if tell:
                tell(0.05, "Collecting the pile heads and the bars round them")
            c = Clashes(project, section, results)
        _CLASHES[k] = c
    c.ctx.rule = section.clashes
    return project, section, c


@app.get(SECTION + "/stamp")
def section_stamp(project_id: str, section_id: str) -> dict:
    """Changes whenever the project, the section's workbook or its results are written: the page keeps
    what a tab loaded and uses it again while this stays the same. Reads no file, so it is quick."""
    try:
        path = store()._path(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "Project not found.") from None
    if not path.exists() or not section_id.isalnum():
        raise HTTPException(404, "Project not found." if not path.exists() else "Section not found.")
    d = store().root / project_id / section_id  # not _dir: a stamp never makes a folder
    files = [path, d / "workbook.json", d / "results.json"]
    return {"stamp": views.key([views.stat(f) for f in files])}


@app.get(SECTION + "/clashes")
def section_clashes(project_id: str, section_id: str, progress: str | None = None) -> dict:
    """The Clashes tab: every pile head's clashes by pile and element, solutions and the what-ifs kept.
    Kept once worked out, so a second look (from any worker) is quick; ``progress`` says how far it is."""
    project, section, results = _results(project_id, section_id)
    _detailed(results, "Clash checks")
    heads_key, key = _clash_keys(project, section)
    d = store()._dir(project_id, section_id)
    kept = views.get(d, "clashes", key)
    if kept is not None:
        return kept
    with _Progress(progress) if progress else contextlib.nullcontext(None) as tell:
        if tell:
            tell.stoppable = False
        project, section, c = _clashes(project_id, section_id, tell)
        out = find_clashes(project, section, c.ctx.results, c=c, tell=tell)
        # Elements designed in Standard mode have no bars to check.
        _, out["standard"] = standard_mod.detailed_only(results, _BARS)
        if tell:
            tell(0.97, "Keeping the answer for next time")
        views.put(d, "clashes", key, out)
        views.put_object(d, "clashes-heads", heads_key, c)  # with each head's solutions worked out
    return out


@app.get(SECTION + "/clashes/head")
def clash_head(project_id: str, section_id: str, group: str, index: int = 0) -> dict:
    """One pile head: its drawing (plan, section, 3D), what clashes, the solutions and the punching links."""
    _, _, c = _clashes(project_id, section_id)
    head = c.head(group, index)
    if head is None:
        raise HTTPException(404, "No such pile head.")
    return _clean(c.entry(head))


class ClashSettingsIn(BaseModel):
    rule: Literal["touch", "ec2"] | None = None
    fixing_tolerance: float | None = Field(None, ge=0, le=50)
    plate_level: Literal["mid", "top"] | None = None
    water_margin: float | None = Field(None, ge=0)
    beam_bars: Literal["straight", "l"] | None = None
    weld: WeldSettings | None = None
    top_levels: dict[str, float] | None = None
    mesh_start: dict[str, float] | None = None
    choices: dict[str, str] | None = None


@app.put(SECTION + "/clashes/settings")
def save_clash_settings(project_id: str, section_id: str, body: ClashSettingsIn) -> dict:
    """The clash rule and the solutions chosen. Saved even while the project is locked: they never
    change the design."""
    project = _get(project_id)
    section = _section(project, section_id)
    before = _ends_from(section.clashes)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(section.clashes, k, v)
    store().save(project)
    results = store().load_results(project_id, section_id)
    if results is not None and _ends_from(section.clashes) != before:
        # Where the pile bars end follows these settings: the real bar lengths and weights again.
        store().save_results(project_id, section_id, apply_connections(results, section.clashes))
    return section.clashes.model_dump(mode="json")


def _ends_from(rule: ClashSettings) -> tuple:
    """The Clashes settings that move where the pile bars end in the element over them."""
    return rule.beam_bars, rule.plate_level, tuple(sorted(rule.top_levels.items()))


@app.post(SECTION + "/clashes/whatif")
def check_whatif(project_id: str, section_id: str, body: WhatIf) -> dict:
    """Bars taken out at a connection, checked again; nothing is saved and the design is unchanged."""
    _, _, c = _clashes(project_id, section_id)
    return c.whatif(body)


@app.post(SECTION + "/clashes/whatifs")
def keep_whatif(project_id: str, section_id: str, body: WhatIf) -> dict:
    """Keep a what-if with the section (replacing one of the same id)."""
    project = _get(project_id)
    section = _section(project, section_id)
    section.clashes.whatifs = [w for w in section.clashes.whatifs if w.id != body.id] + [body]
    store().save(project)
    _, _, c = _clashes(project_id, section_id)
    return c.whatif(body)


@app.delete(SECTION + "/clashes/whatifs/{whatif_id}", status_code=204)
def drop_whatif(project_id: str, section_id: str, whatif_id: str) -> Response:
    project = _get(project_id)
    section = _section(project, section_id)
    section.clashes.whatifs = [w for w in section.clashes.whatifs if w.id != whatif_id]
    store().save(project)
    return Response(status_code=204)


@app.get(SECTION + "/clashes/calc.{fmt}")
def clash_calc(
    project_id: str, section_id: str, fmt: str, group: str = "", index: int = 0, whatif: str = ""
) -> Response:
    """The calculation of one pile head's clashes and solutions, or of a kept what-if, as Word, PDF
    or Excel."""
    if fmt not in RENDERERS:
        raise HTTPException(404, "Calculations are Word (.docx), PDF (.pdf) or Excel (.xlsx).")
    project, section, c = _clashes(project_id, section_id)
    w = None
    if whatif:
        kept = next((x for x in section.clashes.whatifs if x.id == whatif), None)
        if kept is None:
            raise HTTPException(404, "That what-if is not kept any more.")
        group, index = kept.group, kept.head
        w = c.whatif(kept)
    head = c.head(group, index)
    if head is None:
        raise HTTPException(404, "No such pile head.")
    entry = _clean(c.entry(head))
    notes = c.notes + assumptions(c.ctx.rule, c.ctx.settings, c.drawing)
    rep = clash_report.build_calc(project, section, entry, notes, w)
    render, media = RENDERERS[fmt]
    name = clash_report.filename(project, section, entry, w)
    return Response(
        render(rep), media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'}
    )


@app.get(SECTION + "/geometry")
def geometry(project_id: str, section_id: str) -> dict:
    """Element geometry for the 3D view, with the directions found in the workbook check. Kept once
    worked out, until the section's inputs or the workbook change."""
    project = _get(project_id)
    section = _section(project, section_id)
    key = views.key(_view_parts(project, section))
    d = store()._dir(project_id, section_id)
    kept = views.get(d, "geometry", key)
    if kept is not None:
        return kept
    wb = _workbook(project_id, section)
    if wb is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    sheets = factored_elements(section, wb)
    parts, alignment = section_alignment(section, sheets)
    axes = {a["element"]: a.get("local") for a in getattr(wb, "axes", None) or []}
    elements = wall_lines(plan_geometry(section_geometry(wb), sheets, parts, axes), sheets)
    out = {"elements": elements, "axes": wb.summary()["axes"], "alignment": alignment}
    views.put(d, "geometry", key, out)
    return out


@app.get(SECTION + "/joints")
def expansion_joints(project_id: str, section_id: str) -> dict:
    """Where the expansion joints go along the section's berth (Design settings' rules)."""
    project = _get(project_id)
    section = _section(project, section_id)
    wb = _workbook(project_id, section)
    raw, parts = {}, []
    if wb is not None:
        sheets = factored_elements(section, wb)
        parts, _ = section_alignment(section, sheets)
        raw = wb.elements()
    return section_joints(
        project.design,
        section,
        raw,
        parts,
        along_axis(section),
        furniture_mod.positions_for(project, section),
    )


@app.get(SECTION + "/joints.dxf")
def expansion_joints_dxf(project_id: str, section_id: str) -> Response:
    """The expansion joint layout as an AutoCAD DXF: the berth laid out straight, 1:1 in mm."""
    project = _get(project_id)
    section = _section(project, section_id)
    layout = expansion_joints(project_id, section_id)
    if not layout.get("segments"):
        raise HTTPException(409, layout.get("text") or "No joint layout yet.")
    title = f"{project.info.name} - {section.name} - expansion joints"
    name = f"{project.info.name} {section.name} expansion joints".replace('"', "")
    return Response(
        dxf.to_dxf(joints_drawing(layout, project.drawings, title)),
        media_type="application/dxf",
        headers={"Content-Disposition": f'attachment; filename="{name}.dxf"'},
    )


def _king_piles(section: Section, wb) -> list[tuple[float, float, float]]:
    """Plan position and radius (m) of every combi wall king pile in the section's workbook."""
    out = []
    for g in section_geometry(wb):
        el = section.elements.get(g["element"])
        if isinstance(el, CombiWallInput):
            out += [(x, y, el.tube_diameter / 2000) for x, y, *_ in g.get("lines") or []]
    return out


@app.get(SECTION + "/spw.xlsx")
def spw_export(project_id: str, section_id: str) -> Response:
    """Sheet pile wall straining actions (Plaxis sign, multipliers applied) for the sheet pile program."""
    project = _get(project_id)
    section = _section(project, section_id)
    wb = _workbook(project_id, section)
    if wb is None:
        raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
    elements = factored_elements(section, wb)
    spw = [
        name
        for name, combos in elements.items()
        if any(s.parsed and s.parsed.spec.type is ElementType.SHEET_PILE_WALL for s in combos.values())
    ]
    if not spw:
        raise HTTPException(404, "The workbook has no sheet pile wall sheets.")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{project.info.name} {section.name} {spw[0]}").strip("_")
    return Response(
        spw_workbook(
            project.info.name,
            section.name,
            spw[0],
            elements[spw[0]],
            wall if isinstance(wall := section.elements.get(spw[0]), SheetPileInput) else None,
            _king_piles(section, wb),
        ),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}-straining-actions.xlsx"'},
    )


# --- Quay furniture ------------------------------------------------------------------------------------


def _furniture_saved(project_id: str, section_id: str) -> dict | None:
    """The section's furniture as last worked out (for Costing and the drawings)."""
    path = store()._dir(project_id, section_id) / "furniture.json"
    try:
        return json.loads(path.read_text("utf-8")) if path.exists() else None
    except (OSError, ValueError):
        return None


def _berth_geometry(project_id: str, section: Section) -> list[dict]:
    """Element positions from the workbook, kept beside it until the next upload (reading the
    workbook takes a few seconds)."""
    summary = store().workbook_summary(project_id, section.id) or {}
    key = [summary.get("version"), summary.get("uploaded_at")]
    path = store()._dir(project_id, section.id) / "furniture_geometry.json"
    try:
        kept = json.loads(path.read_text("utf-8"))
        if kept.get("key") == key:
            return kept["geometry"]
    except (OSError, ValueError, AttributeError):
        pass
    wb = _workbook(project_id, section)
    if wb is None:
        raise HTTPException(
            409,
            "Upload this section's workbook on the Workbook tab first: "
            "the furniture is laid out on its beams and piles.",
        )
    geometry = section_geometry(wb)
    store()._write_json(path, {"key": key, "geometry": geometry})
    return geometry


def _joints_for_furniture(project_id: str, project: Project, section: Section) -> dict | None:
    """The section's expansion joint layout, kept until its inputs change (it reads the workbook)."""
    summary = store().workbook_summary(project_id, section.id) or {}
    key = hashlib.sha1(
        json.dumps(
            [
                summary.get("version"),
                summary.get("uploaded_at"),
                project.design.joints.model_dump(mode="json"),
                section.joints.model_dump(mode="json"),
                section.costing.model_dump(mode="json"),
                section.alignment.model_dump(mode="json"),
                project.furniture.model_dump(mode="json"),
                section.furniture.model_dump(mode="json"),
            ],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    path = store()._dir(project_id, section.id) / "furniture_joints.json"
    try:
        kept = json.loads(path.read_text("utf-8"))
        if kept.get("key") == key:
            return kept["layout"]
    except (OSError, ValueError, AttributeError):
        pass
    try:
        layout = expansion_joints(project_id, section.id)
    except HTTPException:
        return None
    store()._write_json(path, {"key": key, "layout": layout})
    return layout


def _furniture(project_id: str, section_id: str) -> tuple[Project, Section, dict]:
    project = _get(project_id)
    section = _section(project, section_id)
    geometry = _berth_geometry(project_id, section)
    joints = _joints_for_furniture(project_id, project, section)
    try:
        res = furniture_mod.design(project, section, geometry, joints, _corner_line(project_id, section))
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    store()._write_json(store()._dir(project_id, section_id) / "furniture.json", res)
    return project, section, res


@app.get(SECTION + "/actions")
def element_actions(
    project_id: str, section_id: str, element: str, case: str = "env_abs", action: str = ""
) -> dict:
    """One element's straining actions for its 3D view on the Design tab (triton/actions3d.py): a
    combination's or an envelope's value of one action at every point. Display only: never a design
    input, so it can never make a design stale."""
    project = _get(project_id)
    section = _section(project, section_id)
    d = store()._dir(project_id, section_id)
    key = views.key(_view_parts(project, section), element)
    data = views.get(d, f"actions-{element}", key)
    if data is None:
        wb = _workbook(project_id, section)
        if wb is None:
            raise HTTPException(409, "Upload this section's workbook on the Workbook tab first.")
        factored = factored_elements(section, wb)
        sheets = factored.get(element)
        data = actions3d.element_actions(sheets) if sheets else None
        if data and data["kind"] == "plate":
            parts, _ = section_alignment(section, factored)
            el = section.elements.get(element)
            own = isinstance(el, SlabInput) and el.corner_zone == "own"
            data["regions"] = actions3d.regions(data["points"], parts, el.corner_zone_length if own else None)
        if data:
            views.put(d, f"actions-{element}", key, data)
    if not data:
        raise HTTPException(404, f"No Plaxis results for {element} in this section's workbook.")
    shown = ("kind", "type", "flat", "size", "points", "combinations", "design", "actions")
    shown += ("filled", "regions")
    meta = {k: data.get(k) for k in shown}
    return {"element": element, **meta, **actions3d.pick(data, case, action)}


@app.get(SECTION + "/governing")
def element_governing(project_id: str, section_id: str, element: str) -> dict:
    """Where the design of one element is governed, for its 3D view on the Design tab
    (triton/governing3d.py): a pin at each place a check or AdSec set is taken. Display only."""
    project, section, results = _results(project_id, section_id)
    d = store()._dir(project_id, section_id)
    key = views.key(_view_parts(project, section), _results_stat(project_id, section_id), element)
    kept = views.get(d, f"governing-{element}", key)
    if kept is not None:
        return kept
    wb = _workbook(project_id, section)
    sheets = factored_elements(section, wb).get(element) if wb is not None else None
    out = {"element": element, "points": governing3d.element_points(results, element, sheets or {})}
    views.put(d, f"governing-{element}", key, out)
    return out


class IssuedLoads(BaseModel):
    element: str
    rows: list[dict[str, float | str | None]] = Field(default_factory=list, max_length=200)


@app.post(SECTION + "/issued-check")
def issued_check(project_id: str, section_id: str, body: IssuedLoads) -> dict:
    """Loads typed in a calculation, looked for among the element's own Plaxis results (triton/issued.py):
    the closest node as typed and once scaled (an implied width or multiplier)."""
    from . import issued

    project = _get(project_id)
    section = _section(project, section_id)
    wb = _workbook(project_id, section)
    if wb is None:
        raise HTTPException(404, "This section has no workbook.")
    sheets = factored_elements(section, wb).get(body.element)
    if not sheets:
        raise HTTPException(404, f"{body.element} has no results in the workbook.")
    rows = [
        {k: v for k, v in r.items() if k == "combination" or isinstance(v, int | float)} for r in body.rows
    ]
    return {"element": body.element, "rows": issued.check(sheets, rows)}


@app.get(SECTION + "/drawn")
def drawn_entry(project_id: str, section_id: str, key: str, fresh: bool = False) -> dict:
    """What to show in the form for the bars on a drawing: what was entered for ``key`` (an element, or
    a part of a corner berth), or with ``fresh`` (or nothing entered) the last design's own bars, so
    only what differs on the drawing needs typing."""
    from . import drawn_from

    section = _section(_get(project_id), section_id)
    name = key.split(" · ")[0]
    if name not in section.elements:
        raise HTTPException(404, f"No element {name!r} in this section.")
    kept = section.drawn.get(key) or section.drawn.get(name)
    if kept is not None and not fresh:
        return {"key": key, "from": "saved", "entry": kept.model_dump(mode="json")}
    entry = drawn_from.entry_from(store().load_results(project_id, section_id) or {}, key)
    if entry is None:
        raise HTTPException(404, f"Design {key} once first: the form starts from its bars.")
    if kept is not None:
        entry.drawing = kept.drawing
    return {"key": key, "from": "design", "entry": entry.model_dump(mode="json")}


@app.get(SECTION + "/site")
def section_site(project_id: str, section_id: str) -> dict:
    """The site round the structure for the 3D views: seabed, water, soil, the furniture along the
    berth and the STS crane (triton/site3d.py). Never a design input."""
    project = _get(project_id)
    section = _section(project, section_id)
    key = views.key(_view_parts(project, section, site=True))
    d = store()._dir(project_id, section_id)
    kept = views.get(d, "site", key)
    if kept is not None:
        return kept
    out = _site(project_id, project, section)
    views.put(d, "site", key, out)
    return out


def _geometry(project_id: str, section_id: str) -> dict:
    return geometry(project_id, section_id)


def _site(project_id: str, project: Project, section: Section) -> dict:
    geometry = _berth_geometry(project_id, section)
    try:
        frame = furniture_mod.berth_frame(project, section, geometry)
    except ValueError:
        frame = None
    furn = None
    line = _corner_line(project_id, section)
    plan = _geometry(project_id, section.id)["elements"] if line else None
    if frame is not None and section.furniture.use:
        try:
            joints = _joints_for_furniture(project_id, project, section)
            furn = furniture_mod.design(project, section, geometry, joints, line)
        except (ValueError, HTTPException):
            furn = None
    return site3d.scene(project, section, geometry, frame, furn, line, plan)


def _corner_line(project_id: str, section: Section) -> list[list[float]] | None:
    """A corner (or turned) berth's front beam line in plan, as the 3D view's geometry found it; None
    for a straight berth along the model's axis."""
    try:
        al = geometry(project_id, section.id).get("alignment") or {}
    except HTTPException:
        return None
    parts = al.get("parts") or []
    turned = len(parts) > 1 or any(abs(p.get("rotation_deg") or 0.0) > 1e-6 for p in parts)
    return al.get("points") if turned and len(al.get("points") or []) >= 2 else None


@app.get(SECTION + "/sequence")
def section_sequence(project_id: str, section_id: str, combination: str = "") -> dict:
    """The Construction sequence tab: the stages to play, the existing structure's clashes with the new
    piles and walls, and what its tie rods do to the new wall's movement (triton/sequence.py,
    triton/existing.py). Never a design input."""
    project = _get(project_id)
    section = _section(project, section_id)
    geometry = _berth_geometry(project_id, section)
    out = sequence.stages(project, section, geometry)
    out["existing"] = None
    if not section.existing.use:
        return out
    try:
        frame = furniture_mod.berth_frame(project, section, geometry)
    except ValueError as e:
        out["notes"].append(f"The existing structure cannot be placed: {e}")
        return out
    found = existing.clashes(project, section, geometry, frame)
    shape = None
    if section.existing.system == "combi_wall" and section.existing.tie_rods:
        try:
            shape = section_deformed(project_id, section_id, combination)
        except HTTPException:
            shape = None
    found["tie_rods"] = existing.tie_rods(project, section, geometry, frame, shape)
    if shape:
        found["tie_rods"]["combinations"] = shape.get("combinations", [])
    out["existing"] = found
    return out


@app.get(SECTION + "/furniture")
def section_furniture(project_id: str, section_id: str) -> dict:
    """The Furniture tab: the project's furniture arranged along this section's berth, and designed."""
    return _furniture(project_id, section_id)[2]


@app.get(SECTION + "/furniture/calc.{fmt}")
def furniture_calc(project_id: str, section_id: str, fmt: str) -> Response:
    """The furniture calculation as Word, PDF or Excel."""
    if fmt not in RENDERERS:
        raise HTTPException(404, "Calculations are Word (.docx), PDF (.pdf) or Excel (.xlsx).")
    project, section, res = _furniture(project_id, section_id)
    render, media = RENDERERS[fmt]
    name = drawings.safe_name(f"{project.info.name} {section.name} quay furniture").replace(" ", "_")
    return Response(
        render(furniture_report.build_calc(project, section, res)),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'},
    )


@app.get(SECTION + "/furniture/plan.{fmt}")
def furniture_plan(project_id: str, section_id: str, fmt: str) -> Response:
    """The berth's furniture plan and bolt patterns as an AutoCAD DXF, a drawings file (.crm) or a PNG."""
    project, section, res = _furniture(project_id, section_id)
    name = drawings.safe_name(f"{project.info.name} {section.name} furniture").replace(" ", "_")
    if fmt == "png":
        return Response(furniture_report.plan_png(res), media_type="image/png")
    data = {
        "format": drawings.FORMAT,
        "project": project.info.name,
        "section": section.name,
        "units": "mm",
        "view_prefix": project.drawings.revit_view_prefix,
        "layers": furniture_report.LAYERS,
        "views": furniture_report.views(res),
    }
    if fmt == "dxf":
        return Response(
            dxf.to_dxf(data),
            media_type="application/dxf",
            headers={"Content-Disposition": f'attachment; filename="{name}.dxf"'},
        )
    if fmt == "crm":
        return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="{name}.crm"'})
    raise HTTPException(404, "The plan is .dxf, .crm or .png.")
