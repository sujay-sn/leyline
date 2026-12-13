import { useMemo, useState } from "react";
import { Link } from "react-router";
import type { TeamSnapshot } from "../types/snapshot.ts";
import { usePlanner } from "../app/PlannerData.tsx";
import { useScene } from "../app/Shell.tsx";
import { Avatar, elementVar, Img } from "../components/Art.tsx";
import {
  buildingTeams,
  canFieldTeam,
  characterArt,
  characterKey,
  joinNames,
  readinessPct,
  sharedWithActive,
  sortTeamsForDisplay,
  splitTeamNotes,
  teamBottleneck,
  teamMembers,
  teamPlan,
  teamState,
  unfilledKeySlots,
  type TeamMemberView,
} from "../lib/derive.ts";
import { getCharacterInitials } from "../lib/elements.ts";
import {
  findTeamSettings,
  settingsTakeEffectNote,
  teamPin,
  teamPinInput,
  type TeamPin,
} from "../lib/settings.ts";

const MODE_LABEL: Record<string, string> = {
  abyss: "Spiral Abyss",
  theater: "Imaginarium Theater",
  stygian: "Stygian Onslaught",
  general: "Overworld",
};

function Portrait({ member, bottleneck }: { member: TeamMemberView; bottleneck: boolean }) {
  const art = characterArt(member.character);
  const pct = member.character ? readinessPct(member.character) : null;
  const body = (
    <>
      <span className="portrait-art">
        <Img
          src={art.cutout ?? art.avatar}
          alt=""
          className={art.cutout ? "portrait-cutout" : "portrait-avatar"}
          fallback={<span className="tile-initials">{getCharacterInitials(member.name)}</span>}
        />
      </span>
      <span className="portrait-info">
        <span className="portrait-name">{member.missing ? `${member.name} (not owned)` : member.name}</span>
        <span className="portrait-role">{member.role}</span>
        {member.substituteFor ? (
          <span className="portrait-sub">Standing in for {member.substituteFor}</span>
        ) : null}
        {bottleneck ? (
          <span className="portrait-flag">{member.missing ? "Missing" : `Slowest build, ${pct ?? 0}%`}</span>
        ) : null}
      </span>
    </>
  );
  const className = `portrait${member.missing ? " is-missing" : ""}${bottleneck ? " is-bottleneck" : ""}`;
  return (
    <li style={elementVar(member.character?.roster?.element)}>
      {member.character ? (
        <Link to={`/roster/${characterKey(member.character)}`} className={className}>
          {body}
        </Link>
      ) : (
        <div className={className}>{body}</div>
      )}
    </li>
  );
}

const PIN_LABEL: Record<TeamPin, string> = {
  auto: "Auto",
  active: "Keep active",
  bench: "Keep benched",
  satisfied: "Satisfied",
};

/**
 * How this team gets chosen: by auto-pilot, pinned active or benched, or satisfied (good
 * enough for now: not built, its slot goes to the next team, its characters stay with it).
 * Stored in D1.
 */
function TeamPinControl({
  team,
  compact = false,
  onSaved,
}: {
  team: TeamSnapshot;
  compact?: boolean;
  onSaved: (ok: boolean) => void;
}) {
  const { settings, readOnly, updateTeamSettings } = usePlanner();
  const pin = teamPin(findTeamSettings(settings, team));
  if (readOnly) return null;
  const choose = async (next: TeamPin) => {
    if (next === pin) return;
    onSaved(await updateTeamSettings(team.key, teamPinInput(next)));
  };
  const label = `How ${team.name} is chosen`;
  if (compact) {
    return (
      <select
        className="field pin-select"
        aria-label={label}
        value={pin}
        onChange={(e) => void choose(e.target.value as TeamPin)}
      >
        {(Object.keys(PIN_LABEL) as TeamPin[]).map((key) => (
          <option key={key} value={key}>
            {PIN_LABEL[key]}
          </option>
        ))}
      </select>
    );
  }
  return (
    <div className="segmented pin-segmented" role="group" aria-label={label}>
      {(Object.keys(PIN_LABEL) as TeamPin[]).map((key) => (
        <button key={key} type="button" aria-pressed={pin === key} onClick={() => void choose(key)}>
          {PIN_LABEL[key]}
        </button>
      ))}
    </div>
  );
}

/** What's left on the team, member by member: guaranteed materials, then artifacts. */
function TeamBuildPlan({ team }: { team: TeamSnapshot }) {
  const { index } = usePlanner();
  const plan = teamPlan(team, index);
  const headingId = `plan-${team.key}`;
  return (
    <section className="team-plan" aria-labelledby={headingId}>
      <h3 id={headingId}>
        {plan.left === 0
          ? "Build plan: everything's done"
          : `Build plan: ${plan.left} thing${plan.left === 1 ? "" : "s"} left`}
      </h3>
      <ol className="plan-members">
        {plan.members.map(({ member, plan: work, pct }, i) => (
          <li key={`${member.name}-${i}`} className="plan-member" style={elementVar(member.character?.roster?.element)}>
            <div className="plan-member-head">
              <Avatar char={member.character} name={member.name} size="sm" />
              <span className="plan-member-name">
                {member.character ? (
                  <Link to={`/roster/${characterKey(member.character)}`}>{member.name}</Link>
                ) : (
                  member.name
                )}
                <span className="muted">{member.role}</span>
              </span>
              <span className="plan-member-status">
                {member.missing
                  ? "Not owned"
                  : work.left === 0
                    ? "Done"
                    : `${pct ?? 0}%, ${work.left} left`}
              </span>
            </div>
            {work.guaranteed.length > 0 ? (
              <p className="plan-line">
                <span className="plan-kind">Levels</span> {work.guaranteed.join(", ")}
              </p>
            ) : null}
            {work.artifacts.length > 0 ? (
              <p className="plan-line">
                <span className="plan-kind">Artifacts</span> {work.artifacts.join(", ")}
              </p>
            ) : null}
            {work.later.length > 0 ? (
              <p className="plan-line is-later">
                <span className="plan-kind">Perfect later</span> {work.later.join(", ")}
              </p>
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}

function ActiveTeam({ team, onPinSaved }: { team: TeamSnapshot; onPinSaved: (ok: boolean) => void }) {
  const { index } = usePlanner();
  const members = teamMembers(team, index);
  const bottleneck = teamBottleneck(members);
  const { summary, hints } = splitTeamNotes(team.notes);
  const keyHints = hints.filter((h) => h.startsWith("Key C"));
  return (
    <article className="team-feature" aria-labelledby={`team-${team.key}`}>
      <header className="team-feature-head">
        <div>
          <h2 id={`team-${team.key}`}>{team.name}</h2>
          <p className="muted">
            {team.archetype}
            {team.mode ? ` for ${MODE_LABEL[team.mode] ?? team.mode}` : ""}
            {team.usage_pct !== null ? `, used by ${team.usage_pct.toFixed(1)}% of players` : ""}
          </p>
        </div>
        <div className="team-figures">
          {team.readiness_pct !== null ? (
            <div className="team-ready">
              <span className="num">{team.readiness_pct}%</span>
              <span className="muted">ready</span>
            </div>
          ) : null}
          {typeof team.account_potential === "number" ? (
            <div className="team-ready is-potential">
              <span className="num">{team.account_potential}%</span>
              <span className="muted">potential</span>
            </div>
          ) : null}
        </div>
      </header>
      <TeamPinControl team={team} onSaved={onPinSaved} />
      <ol className="portraits">
        {members.map((member, i) => (
          <Portrait key={`${member.name}-${i}`} member={member} bottleneck={bottleneck === member} />
        ))}
      </ol>
      <TeamBuildPlan team={team} />
      {summary ? <p className="team-summary">{summary}</p> : null}
      {keyHints.length > 0 ? (
        <details className="team-hints">
          <summary>Constellations that matter</summary>
          <ul>
            {keyHints.map((hint) => (
              <li key={hint}>{hint.replace(/^Key /, "")}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </article>
  );
}

/** A team that's good enough for now, with a button to build it again. */
function SatisfiedRow({ team, onPinSaved }: { team: TeamSnapshot; onPinSaved: (ok: boolean) => void }) {
  const { index, settings, readOnly, updateTeamSettings } = usePlanner();
  const members = teamMembers(team, index);
  const pct = team.readiness_pct ?? 0;
  const resumed = teamPin(findTeamSettings(settings, team)) !== "satisfied";
  return (
    <li className="bench-row">
      <span className="bench-avatars">
        {members.map((m, i) => (
          <Avatar key={`${m.name}-${i}`} char={m.character} name={m.name} size="sm" />
        ))}
      </span>
      <span className="bench-name">
        <span>{team.name}</span>
        <span className="muted">
          {[team.archetype, resumed ? "back to building from the next run" : ""]
            .filter(Boolean)
            .join(", ")}
        </span>
      </span>
      <span className="bench-ready" aria-label={`${pct}% ready`}>
        <span className="bench-bar">
          <span style={{ inlineSize: `${pct}%` }} />
        </span>
        <span className="num">{pct}%</span>
      </span>
      {readOnly ? null : (
        <button
          type="button"
          className="button button-quiet"
          disabled={resumed}
          onClick={async () => onPinSaved(await updateTeamSettings(team.key, teamPinInput("active")))}
        >
          Resume
        </button>
      )}
    </li>
  );
}

/** Why a benched team is on the bench, in a few words. */
function benchReason(team: TeamSnapshot, teams: readonly TeamSnapshot[], bottleneck: TeamMemberView | null): string {
  const unfilled = unfilledKeySlots(team);
  if (unfilled.length > 0) return `needs ${joinNames(unfilled.map((slot) => slot.requested_character))}`;
  const shared = sharedWithActive(team, teams);
  if (shared) return `shares ${joinNames(shared.names)} with ${shared.team.name}`;
  return bottleneck ? `waiting on ${bottleneck.name}` : "";
}

function BenchRow({
  team,
  teams,
  onPinSaved,
}: {
  team: TeamSnapshot;
  teams: readonly TeamSnapshot[];
  onPinSaved: (ok: boolean) => void;
}) {
  const { index } = usePlanner();
  const members = teamMembers(team, index);
  const bottleneck = teamBottleneck(members);
  const reason = benchReason(team, teams, bottleneck);
  const potential = typeof team.account_potential === "number" ? `${team.account_potential}% potential` : "";
  const pct = team.readiness_pct ?? 0;
  return (
    <li className="bench-row">
      <span className="bench-avatars">
        {members.map((m, i) => (
          <Avatar key={`${m.name}-${i}`} char={m.character} name={m.name} size="sm" />
        ))}
      </span>
      <span className="bench-name">
        <span>{team.name}</span>
        <span className="muted">
          {[team.archetype, potential, reason].filter(Boolean).join(", ")}
        </span>
      </span>
      <span className="bench-ready" aria-label={`${pct}% ready`}>
        <span className="bench-bar">
          <span style={{ inlineSize: `${pct}%` }} />
        </span>
        <span className="num">{pct}%</span>
      </span>
      <TeamPinControl team={team} compact onSaved={onPinSaved} />
    </li>
  );
}

export function TeamsPage() {
  const { snapshot, index, characters } = usePlanner();
  const teams = useMemo(() => sortTeamsForDisplay(snapshot?.teams ?? []), [snapshot]);
  // Focus team first, then the engine's order.
  const active = useMemo(() => buildingTeams(snapshot?.teams ?? [], characters), [snapshot, characters]);
  const satisfied = teams.filter((t) => teamState(t) === "satisfied");
  const bench = teams.filter((t) => teamState(t) === "bench");
  const fieldable = teams.filter(canFieldTeam).length;
  const lead = active[0] ? teamMembers(active[0], index)[0]?.character ?? null : null;
  useScene(lead);
  const [pinNote, setPinNote] = useState("");
  const onPinSaved = (ok: boolean) =>
    setPinNote(ok ? settingsTakeEffectNote() : "Couldn't save that pin. Check that the planner API is running.");

  return (
    <div className="teams" style={elementVar(lead?.roster?.element)}>
      <header className="page-head">
        <h1 id="page-title" tabIndex={-1}>
          Teams
        </h1>
        <p className="muted">
          {active.length > 0
            ? `Your ${active.length === 1 ? "active team" : `${active.length} active teams`} for this cycle, chosen from ${fieldable} meta ${fieldable === 1 ? "team" : "teams"} you can field.`
            : "No team is active yet. The next plan picks them."}
        </p>
        {teams.some((t) => typeof t.account_potential === "number") ? (
          <p className="muted potential-note">
            Potential is how much of a team's full strength your constellations and weapons allow once
            levels, talents and artifacts are done.
          </p>
        ) : null}
        <p className="pin-note" role="status">
          {pinNote}
        </p>
      </header>

      {active.map((team) => (
        <ActiveTeam key={team.key} team={team} onPinSaved={onPinSaved} />
      ))}

      {satisfied.length > 0 ? (
        <section className="bench" aria-labelledby="satisfied-heading">
          <h2 id="satisfied-heading">Satisfied for now</h2>
          <p className="muted bench-note">
            Good enough for now. They aren't built, their slot went to the next team, and no
            other team uses their characters.
          </p>
          <ul>
            {satisfied.map((team) => (
              <SatisfiedRow key={team.key} team={team} onPinSaved={onPinSaved} />
            ))}
          </ul>
        </section>
      ) : null}

      {bench.length > 0 ? (
        <section className="bench" aria-labelledby="bench-heading">
          <h2 id="bench-heading">On the bench</h2>
          <ul>
            {bench.map((team) => (
              <BenchRow key={team.key} team={team} teams={teams} onPinSaved={onPinSaved} />
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
