from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .canvas import VirtualCanvas
from .conditions import ConditionContext
from .errors import BudgetExceeded, CanvasOverflow, CycleDetected, GlyphRenderError
from .package import GlyphSpec, Package
from .profiles import LayoutProfile, MachinePolicy
from .analysis import AdmissionReport


BUILTIN_FALLBACK_ID = "__studio_approved_question__"

# A system-font-free declarative "?" drawn from six unit squares.
BUILTIN_FALLBACK_OPS: list[dict[str, Any]] = [
    {"op": "square", "x": 0, "y": 0, "size": 1},
    {"op": "square", "x": 1, "y": 0, "size": 1},
    {"op": "square", "x": 2, "y": 0, "size": 1},
    {"op": "square", "x": 2, "y": 1, "size": 1},
    {"op": "square", "x": 1, "y": 2, "size": 1},
    {"op": "square", "x": 1, "y": 4, "size": 1},
]


BUILTIN_FALLBACK_ARTIST = "__studio_approved_fallback__"


@dataclass
class CellRecord:
    value: int
    artists: tuple[str, ...]
    layer: str | None = None
    op_index: int = 0
    primitive_id: str = ""


@dataclass
class ProvenanceEvent:
    sequence: int
    op: str
    primitive_id: str
    layer: str | None
    artists: tuple[str, ...]
    x: int
    y: int
    w: int
    h: int
    before: tuple[int | None, ...]
    after: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "op": self.op,
            "primitive_id": self.primitive_id,
            "layer": self.layer,
            "artists": list(self.artists),
            "x": self.x,
            "y": self.y,
            "w": self.w,
            "h": self.h,
            "before": list(self.before),
            "after": list(self.after),
        }


@dataclass
class Meter:
    work_budget: int
    cell_budget: int
    work_used: int = 0
    cell_writes: int = 0
    ops_executed: int = 0
    refs_followed: int = 0
    branches_evaluated: int = 0
    max_depth_reached: int = 1

    def charge_dispatch(self, policy: MachinePolicy) -> None:
        if self.work_used + 1 > policy.work_budget:
            raise BudgetExceeded("work", policy.work_budget, self.work_used + 1)
        self.work_used += 1
        self.ops_executed += 1

    def charge_cell(self, policy: MachinePolicy) -> None:
        if self.cell_writes + 1 > policy.cell_budget:
            raise BudgetExceeded("cell_writes", policy.cell_budget, self.cell_writes + 1)
        if self.work_used + 1 > policy.work_budget:
            raise BudgetExceeded("work", policy.work_budget, self.work_used + 1)
        self.cell_writes += 1
        self.work_used += 1

    def to_dict(self) -> dict[str, int]:
        return {
            "work_used": self.work_used,
            "work_budget": self.work_budget,
            "cell_writes": self.cell_writes,
            "cell_budget": self.cell_budget,
            "ops_executed": self.ops_executed,
            "refs_followed": self.refs_followed,
            "branches_evaluated": self.branches_evaluated,
            "max_depth_reached": self.max_depth_reached,
        }


@dataclass
class AttemptResult:
    ok: bool
    primitive_id: str
    meter: Meter
    failure_reason: str | None = None
    failure_message: str | None = None
    stage: dict[tuple[int, int], CellRecord] = field(default_factory=dict)
    provenance_events: list[ProvenanceEvent] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out = self.meter.to_dict()
        out.update(
            {
                "ok": self.ok,
                "primitive_id": self.primitive_id,
                "failure_reason": self.failure_reason,
                "failure_message": self.failure_message,
                "staged_unique_cells": len(self.stage),
                "cell_claims": [
                    {
                        "x": x,
                        "y": y,
                        "artists": list(record.artists),
                        "layer": record.layer,
                        "primitive_id": record.primitive_id,
                        "op_index": record.op_index,
                    }
                    for (x, y), record in sorted(self.stage.items())
                    if record.value == 1
                ],
                "provenance_events": [event.to_dict() for event in self.provenance_events],
            }
        )
        return out


Resolver = Callable[[str], list[dict[str, Any]]]


def execute_declaration(
    root_id: str,
    root_ops: list[dict[str, Any]],
    resolver: Resolver,
    context: ConditionContext,
    policy: MachinePolicy,
    origin_x: int = 0,
    origin_y: int = 0,
    *,
    package: Package | None = None,
    active_artists: tuple[str, ...] = (),
    active_layer: str | None = None,
) -> AttemptResult:
    """Execute one glyph into a private stage.

    A raised resource/safety error is converted to a failed AttemptResult.  The
    caller must only copy ``stage`` to the visible canvas when ok is true.
    """

    meter = Meter(work_budget=policy.work_budget, cell_budget=policy.cell_budget)
    stage: dict[tuple[int, int], CellRecord] = {}
    events: list[ProvenanceEvent] = []
    event_sequence = 0

    def rights_for(op: dict[str, Any], layer_id: str | None, inherited: tuple[str, ...]) -> tuple[str, ...]:
        explicit = tuple(op.get("owners", ()))
        if explicit:
            return explicit
        if layer_id is not None and package is not None and layer_id in package.layers:
            return package.layers[layer_id].owners
        return inherited

    def layer_for(op: dict[str, Any], inherited: str | None) -> str | None:
        return op.get("layer", inherited)

    def record_event(
        op_kind: str,
        primitive_id: str,
        layer_id: str | None,
        artists: tuple[str, ...],
        base_x: int,
        base_y: int,
        width: int,
        height: int,
        before: tuple[int | None, ...],
        after: tuple[int, ...],
    ) -> None:
        nonlocal event_sequence
        event_sequence += 1
        events.append(
            ProvenanceEvent(
                sequence=event_sequence,
                op=op_kind,
                primitive_id=primitive_id,
                layer=layer_id,
                artists=artists,
                x=base_x,
                y=base_y,
                w=width,
                h=height,
                before=before,
                after=after,
            )
        )

    def run_ops(
        ops: list[dict[str, Any]],
        ox: int,
        oy: int,
        active: frozenset[str],
        depth: int,
        inherited_artists: tuple[str, ...],
        inherited_layer: str | None,
        primitive_id: str,
    ) -> None:
        nonlocal event_sequence
        meter.max_depth_reached = max(meter.max_depth_reached, depth)
        if depth > policy.max_ref_depth:
            raise BudgetExceeded("ref_depth", policy.max_ref_depth, depth)

        for op_index, op in enumerate(ops):
            kind = op["op"]
            meter.charge_dispatch(policy)
            layer_id = layer_for(op, inherited_layer)
            artists = rights_for(op, layer_id, inherited_artists)

            if kind in {"block", "erase"}:
                width = op.get("w", op.get("size", 1))
                height = op.get("h", op.get("size", 1))
                base_x = ox + op["x"]
                base_y = oy + op["y"]
                # Validate the whole block and charge its declared cell work
                # before touching the private stage.
                for j in range(height):
                    for i in range(width):
                        ax = base_x + i
                        ay = base_y + j
                        if not (0 <= ax < policy.canvas_width and 0 <= ay < policy.canvas_height):
                            raise CanvasOverflow(ax, ay, policy.canvas_width, policy.canvas_height)
                before: list[int | None] = []
                after: list[int] = []
                for j in range(height):
                    for i in range(width):
                        coordinate = (base_x + i, base_y + j)
                        before.append(stage[coordinate].value if coordinate in stage else None)
                        meter.charge_cell(policy)
                target_value = 0 if kind == "erase" else 1
                for j in range(height):
                    for i in range(width):
                        coordinate = (base_x + i, base_y + j)
                        if kind == "erase":
                            stage[coordinate] = CellRecord(
                                value=0,
                                artists=artists,
                                layer=layer_id,
                                op_index=op_index,
                                primitive_id=primitive_id,
                            )
                            after.append(0)
                        elif coordinate not in stage or stage[coordinate].value == 0:
                            # 添墨只填空格：已经有墨的格保留原笔和原归属。
                            stage[coordinate] = CellRecord(
                                value=1,
                                artists=artists,
                                layer=layer_id,
                                op_index=op_index,
                                primitive_id=primitive_id,
                            )
                            after.append(1)
                        else:
                            after.append(1)
                record_event(
                    kind,
                    primitive_id,
                    layer_id,
                    artists,
                    base_x,
                    base_y,
                    width,
                    height,
                    tuple(before),
                    tuple(after),
                )

            elif kind == "ref":
                ref = op["ref"]
                if ref in active:
                    chain = tuple(active) + (ref,)
                    raise CycleDetected(ref, chain)
                meter.refs_followed += 1
                ref_ops = resolver(ref)
                next_active = active | {ref}
                run_ops(
                    ref_ops,
                    ox + op["x"],
                    oy + op["y"],
                    next_active,
                    depth + 1,
                    artists,
                    layer_id,
                    ref,
                )

            else:  # branch
                meter.branches_evaluated += 1
                selected: dict[str, Any] | None = None
                for case in op["cases"]:
                    if case["otherwise"] or context.matches(case["when"]):
                        selected = case
                        break
                if selected is None:  # parser inserts implicit otherwise
                    continue
                run_ops(
                    selected["ops"],
                    ox,
                    oy,
                    active,
                    depth,
                    inherited_artists,
                    inherited_layer,
                    primitive_id,
                )

    try:
        run_ops(root_ops, origin_x, origin_y, frozenset({root_id}), 1, active_artists, active_layer, root_id)
        return AttemptResult(True, root_id, meter, stage=stage, provenance_events=events)
    except GlyphRenderError as exc:
        reason = type(exc).__name__
        return AttemptResult(
            False,
            root_id,
            meter,
            failure_reason=reason,
            failure_message=str(exc),
            stage={},  # explicitly discard any partial stage
            provenance_events=[],
        )


@dataclass
class GlyphResult:
    index: int
    requested_char: str
    rendered_char: str
    outcome: str  # committed | substituted | classic_preapproved
    promised_whole: bool
    advance: int
    x: int
    y: int
    requested_attempt: dict[str, Any] | None
    final_attempt: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "requested_char": self.requested_char,
            "rendered_char": self.rendered_char,
            "outcome": self.outcome,
            "promised_whole": self.promised_whole,
            "advance": self.advance,
            "x": self.x,
            "y": self.y,
            "requested_attempt": self.requested_attempt,
            "final_attempt": self.final_attempt,
        }


class LayoutEngine:
    def __init__(self, package: Package, admission: AdmissionReport, policy: MachinePolicy | None = None):
        self.package = package
        self.admission = admission
        self.policy = policy or MachinePolicy()
        self.policy.validate()

    def resolver(self) -> Resolver:
        def resolve(pid: str) -> list[dict[str, Any]]:
            if pid == BUILTIN_FALLBACK_ID:
                return BUILTIN_FALLBACK_OPS
            return self.package.primitives[pid]

        return resolve

    def _execute_spec(
        self,
        spec: GlyphSpec,
        context: ConditionContext,
        x: int,
        y: int,
        *,
        active_artists: tuple[str, ...] = (),
        active_layer: str | None = None,
    ) -> AttemptResult:
        ops = self.package.primitives[spec.root]
        return execute_declaration(
            spec.root,
            ops,
            self.resolver(),
            context,
            self.policy,
            x,
            y,
            package=self.package,
            active_artists=active_artists,
            active_layer=active_layer,
        )

    def _builtin_spec(self) -> GlyphSpec:
        return GlyphSpec("?", BUILTIN_FALLBACK_ID, advance=4)

    def _approved_fallback_spec(self) -> tuple[GlyphSpec, str]:
        fb_char = self.package.fallback_char
        if fb_char is not None:
            spec = self.package.glyphs[fb_char]
            if self.admission.fallback_admitted:
                return spec, "package_classic_fallback"
        return self._builtin_spec(), "studio_builtin_fallback"

    def _fallback_rights(self, kind: str) -> tuple[str, ...]:
        if kind == "studio_builtin_fallback" or kind == "studio_builtin_fallback_after_package_failure":
            return (BUILTIN_FALLBACK_ARTIST,)
        return self.package.fallback_rights or (BUILTIN_FALLBACK_ARTIST,)

    def _ink_width(self, char: str) -> int:
        glyph = self.package.glyphs.get(char)
        if glyph is None:
            return 3
        ga = self.admission.glyphs.get(char)
        if ga is not None and ga.bound.finite and ga.bound.bbox is not None:
            return max(1, ga.bound.bbox.width)
        return 3

    def lock(self, profile: LayoutProfile, lock_id: str) -> dict[str, Any]:
        if profile.line_width > self.policy.canvas_width:
            from .errors import LayoutOverflow

            raise LayoutOverflow(
                f"line_width {profile.line_width} exceeds canvas width {self.policy.canvas_width}"
            )

        canvas = VirtualCanvas(self.policy.canvas_width, self.policy.canvas_height)
        context = ConditionContext(profile)
        results: list[GlyphResult] = []
        cell_claims: dict[tuple[int, int], CellRecord] = {}
        provenance_events: list[ProvenanceEvent] = []
        x = 0
        y = 0
        line_height = profile.line_height or self.policy.line_height

        for index, char in enumerate(profile.text):
            if char == "\n":
                x = 0
                y += line_height
                continue
            if char == " ":
                x += 2
                continue

            requested_spec = self.package.glyphs.get(char)
            advance = requested_spec.advance if requested_spec else 4
            ink_width = self._ink_width(char)

            if x > 0 and x + ink_width > profile.line_width:
                x = 0
                y += line_height

            if y + 5 > self.policy.canvas_height:
                from .errors import LayoutOverflow

                raise LayoutOverflow(f"line {y // line_height + 1} exceeds canvas height")
            if x + min(ink_width, 3) > self.policy.canvas_width:
                from .errors import LayoutOverflow

                raise LayoutOverflow(f"glyph at x={x} exceeds canvas width")

            requested_record: dict[str, Any] | None = None
            final_attempt: AttemptResult | None = None
            rendered_char = char
            outcome = "committed"

            classic_allowed = (
                profile.mode == "classic"
                and char in self.admission.glyphs
                and self.admission.glyphs[char].admitted
            )
            live_allowed = profile.mode == "live"

            if profile.mode == "classic" and not classic_allowed:
                fallback_spec, fallback_kind = self._approved_fallback_spec()
                requested_record = {
                    "ok": False,
                    "skipped": "not_classically_admitted",
                    "admission_reasons": (
                        self.admission.glyphs[char].reasons
                        if char in self.admission.glyphs
                        else ["missing_glyph"]
                    ),
                }
                final_attempt = self._execute_spec(
                    fallback_spec,
                    context,
                    x,
                    y,
                    active_artists=self._fallback_rights(fallback_kind),
                )
                if not final_attempt.ok:
                    builtin = self._builtin_spec()
                    final_attempt = execute_declaration(
                        builtin.root,
                        BUILTIN_FALLBACK_OPS,
                        self.resolver(),
                        context,
                        self.policy,
                        x,
                        y,
                        package=self.package,
                        active_artists=(BUILTIN_FALLBACK_ARTIST,),
                    )
                    fallback_kind = "studio_builtin_fallback_after_package_failure"
                rendered_char = fallback_spec.char
                outcome = "classic_preapproved_substitution"

            elif profile.mode in {"live", "classic"}:
                if requested_spec is None:
                    requested_record = {
                        "ok": False,
                        "failure_reason": "MissingGlyph",
                        "failure_message": f"package has no glyph for {char!r}",
                    }
                else:
                    attempt = self._execute_spec(requested_spec, context, x, y)
                    requested_record = attempt.to_dict()
                    if attempt.ok:
                        final_attempt = attempt

                if final_attempt is None or not final_attempt.ok:
                    fallback_spec, fallback_kind = self._approved_fallback_spec()
                    fallback_attempt = self._execute_spec(
                        fallback_spec,
                        context,
                        x,
                        y,
                        active_artists=self._fallback_rights(fallback_kind),
                    )
                    if fallback_attempt.ok:
                        final_attempt = fallback_attempt
                        rendered_char = fallback_spec.char
                    else:
                        builtin = self._builtin_spec()
                        builtin_attempt = execute_declaration(
                            builtin.root,
                            BUILTIN_FALLBACK_OPS,
                            self.resolver(),
                            context,
                            self.policy,
                            x,
                            y,
                        )
                        if not builtin_attempt.ok:
                            # Minimum policy is validated; this should be unreachable.
                            raise RuntimeError(f"approved builtin fallback failed: {builtin_attempt.failure_message}")
                        final_attempt = builtin_attempt
                        rendered_char = "?"
                        fallback_kind = "studio_builtin_fallback"
                    outcome = "substituted"
            else:
                # Defensive: profile mode is validated above.
                raise ValueError(f"unknown layout mode {profile.mode}")

            assert final_attempt is not None and final_attempt.ok
            for event in final_attempt.provenance_events:
                event.sequence = len(provenance_events) + 1
                provenance_events.append(event)
            for (px, py), record in final_attempt.stage.items():
                canvas.paint(px, py, record.value)
                if record.value == 1:
                    cell_claims[(px, py)] = record
                else:
                    cell_claims.pop((px, py), None)

            results.append(
                GlyphResult(
                    index=index,
                    requested_char=char,
                    rendered_char=rendered_char,
                    outcome=outcome,
                    promised_whole=(outcome == "committed"),
                    advance=advance,
                    x=x,
                    y=y,
                    requested_attempt=requested_record,
                    final_attempt=final_attempt.to_dict() | {"fallback_kind": fallback_kind if outcome != "committed" else "requested_glyph"},
                )
            )

            x += advance

        any_substitution = any(r.outcome != "committed" for r in results)
        final_cell_claims = [
            {
                "x": x,
                "y": y,
                "artists": list(record.artists),
                "layer": record.layer,
                "primitive_id": record.primitive_id,
                "op_index": record.op_index,
            }
            for (x, y), record in sorted(cell_claims.items())
        ]
        artist_cell_counts: dict[str, int] = {}
        artist_shares: dict[str, float] = {}
        for record in cell_claims.values():
            for artist in record.artists:
                artist_cell_counts[artist] = artist_cell_counts.get(artist, 0) + 1
        # A shared cell is a full attribution point for every rights holder,
        # so shares can total more than 1 when one stroke has several owners.
        for artist, count in artist_cell_counts.items():
            artist_shares[artist] = count / len(cell_claims) if cell_claims else 0.0

        if profile.mode == "classic" and not any_substitution:
            promise = "whole_line_install_time_guaranteed"
        elif not any_substitution:
            promise = "whole_line_committed_for_locked_profile"
        else:
            promise = "complete_line_with_approved_substitutions"

        return {
            "lock_id": lock_id,
            "status": "locked",
            "promise": promise,
            "package_id": self.package.package_id,
            "package_hash": self.package.content_hash,
            "admission_id": self.admission.admission_id,
            "profile": profile.to_dict() | {
                "text": profile.text,
                "canvas_width": self.policy.canvas_width,
                "canvas_height": self.policy.canvas_height,
                "work_budget": self.policy.work_budget,
                "cell_budget": self.policy.cell_budget,
            },
            "condition_decisions": context.decision_records(),
            "glyph_results": [r.to_dict() for r in results],
            "cell_claims": final_cell_claims,
            "rights_holders": sorted(artist_cell_counts),
            "artist_usage": {
                artist: {
                    "ink_cells": artist_cell_counts[artist],
                    "share": artist_shares[artist],
                }
                for artist in sorted(artist_cell_counts)
            },
            "provenance_events": [event.to_dict() for event in provenance_events],
            "canvas": {
                "width": canvas.width,
                "height": canvas.height,
                "matrix": canvas.matrix(),
                "ascii": canvas.render_ascii(),
                "unicode": canvas.render_unicode(),
                "filled_cells": canvas.filled_count(),
            },
        }
