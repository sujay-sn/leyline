import { useMemo, useState } from "react";
import { Link } from "react-router";
import type {
  MaterialReasonSnapshot,
  ResinMode,
  ResinStepSnapshot,
  SnapshotV1,
  TeamSnapshot,
} from "../types/snapshot.ts";
import { usePlanner, useNow } from "../app/PlannerData.tsx";
import { useScene } from "../app/Shell.tsx";
import { Avatar, AvatarStack, elementVar, Img } from "../components/Art.tsx";
import { NextExploration } from "../components/Guides.tsx";
import { Icon } from "../components/Icon.tsx";
import { LiquidGlass } from "../components/LiquidGlass.tsx";
import {
  buildDailyChips,
  buildingTeams,
  characterArt,
  characterKey,
  type DailyChip,
  farmableToday,
  focusCharacter,
  groupPickups,
  liveServerDay,
  longServerDate,
  resetsSince,
  pickupTaskKey,
  respawnAt,
  runTaskKey,
  serverWeekdayName,
  type StepAvailability,
  stepAvailability,
  teamOf,
  teamPlan,
  todayTaskKeys,
  tracksRespawn,
} from "../lib/derive.ts";
import { itemKeyOf } from "../lib/materialKey.ts";
import { reasonText, visibleReasons } from "../lib/reasons.ts";
import { findCollection, findTeamSettings, teamPin, teamPinInput } from "../lib/settings.ts";
import { resinSpendsSinceReading } from "../lib/ticks.ts";
import { charArtStyle, claimCharArt } from "../lib/transitions.ts";
import { buildOverworldTasks, type BudgeterOverworldTask } from "../lib/resinBudgeter.ts";
import {
  computeResinTracker,
  computeServerResetCountdown,
  formatInTimeZone,
} from "../lib/time.ts";

const CATEGORY_LABEL: Record<string, string> = {
  talent_book: "Talent domain",
  weapon: "Weapon domain",
  weapon_material: "Weapon domain",
  artifact: "Artifact domain",
  boss: "World boss",
  world_boss: "World boss",
  weekly_boss: "Weekly boss",
  ley_line: "Ley line",
};

function categoryLabel(category: string): string {
  return CATEGORY_LABEL[category] ?? category.replace(/_/g, " ");
}

/* ---------- hero ---------- */

function ResinMeter({ current, max, urgent }: { current: number; max: number; urgent: boolean }) {
  const pct = Math.max(0, Math.min(100, (current / Math.max(1, max)) * 100));
  return (
    <div
      className={`resin-meter${urgent ? " is-urgent" : ""}`}
      role="meter"
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={current}
      aria-label="Original resin"
    >
      <div className="resin-meter-fill" style={{ inlineSize: `${pct}%` }}>
        <span className="resin-meter-surface" />
      </div>
    </div>
  );
}

function resinMessage(
  isFull: boolean,
  fullIn: string,
  snapshot: SnapshotV1,
): { text: string; urgent: boolean } {
  const budget = snapshot.resin_plan.budget;
  if (isFull) {
    return {
      text: "Your resin is capped. Every minute it sits here, regen is wasted.",
      urgent: true,
    };
  }
  if (budget.capped_before_reset) {
    return { text: `Full in ${fullIn}, before the next reset. Spend some before then.`, urgent: false };
  }
  return { text: `Full in ${fullIn}.`, urgent: false };
}

function TodayHero({
  snapshot,
  doneCount,
  totalCount,
  chips,
  chipsFrom,
}: {
  snapshot: SnapshotV1;
  doneCount: number;
  totalCount: number;
  chips: DailyChip[];
  /** Weekday the notes were taken on, when that was before the last reset. */
  chipsFrom: string | null;
}) {
  const { characters, isDemo, sessionStartMs, ticks } = usePlanner();
  const now = useNow(1000);
  const mode = isDemo ? "demo" : "live";
  const focus = focusCharacter(characters);
  const focusTeam = focus?.building ? teamOf(focus, buildingTeams(snapshot.teams, characters)) : null;
  const art = characterArt(focus);
  const resin = computeResinTracker({
    notes: snapshot.notes,
    generatedAt: snapshot.generated_at,
    localTz: snapshot.local_tz,
    mode,
    nowMs: now,
    sessionStartMs,
    spends: resinSpendsSinceReading(snapshot, ticks),
  });
  const reset = computeServerResetCountdown({
    nextResetUtc: snapshot.next_reset_utc,
    localTz: snapshot.local_tz,
    mode,
    nowMs: now,
  });
  const today = liveServerDay(snapshot.server_day, snapshot.next_reset_utc, now);
  const allDone = totalCount > 0 && doneCount === totalCount;
  const message = resin ? resinMessage(resin.isFull, resin.formattedHms, snapshot) : null;

  return (
    <section className="hero" aria-labelledby="page-title" style={elementVar(focus?.roster?.element)}>
      <div className="hero-copy">
        <h1 id="page-title" tabIndex={-1} className="hero-day">
          {serverWeekdayName(today)}
        </h1>
        <p className="hero-date">
          {longServerDate(today)} on the Asia server.{" "}
          <span className="num">{reset.formattedHms}</span> until reset.
        </p>

        <LiquidGlass as="section" className="resin-plate" radius={28} bezel={24} strength={30}>
          {allDone ? (
            <div className="resin-done">
              <p className="resin-done-title">You're done for today.</p>
              <p className="muted">
                Everything on the plan is ticked off. The next plan arrives after reset.
              </p>
            </div>
          ) : resin ? (
            <>
              <div className="resin-figure">
                <span className="resin-value num">{resin.currentResin}</span>
                <span className="resin-max">/ {resin.maxResin} resin</span>
              </div>
              <ResinMeter current={resin.currentResin} max={resin.maxResin} urgent={resin.isFull} />
              {message ? (
                <p className={`resin-message${message.urgent ? " is-urgent" : ""}`}>{message.text}</p>
              ) : null}
            </>
          ) : (
            <p className="muted">Real-time notes weren't available for this snapshot.</p>
          )}
          {totalCount > 0 ? (
            <p className="resin-progress">
              <span className="num">{doneCount}</span> of <span className="num">{totalCount}</span>{" "}
              tasks done
            </p>
          ) : null}
        </LiquidGlass>

        {chips.length > 0 ? (
          <div className="daily-status">
            <ul className="daily-chips" aria-label="Daily status">
              {chips.map((chip) => (
                <li key={chip.key} className={chip.attention ? "is-attention" : undefined}>
                  {chip.text}
                </li>
              ))}
            </ul>
            {chipsFrom ? (
              <p className="daily-chips-note">
                Worked out from {chipsFrom}'s sync. Check the game for exact counts.
              </p>
            ) : null}
          </div>
        ) : null}
        <NextExploration matches={snapshot.guides ?? null} />
      </div>

      {focus && art.cutout ? (
        <Link
          to={`/roster/${characterKey(focus)}`}
          className="hero-figure"
          aria-label={`${focus.name}, your top build. Open details`}
          viewTransition
          onClick={(e) => claimCharArt(e.currentTarget.querySelector("[data-char-art]"))}
        >
          <span className="hero-cutout-frame" data-char-art style={charArtStyle(characterKey(focus))}>
            <Img src={art.cutout} alt="" className="hero-cutout" eager />
          </span>
          <span className="hero-figure-caption">
            <span className="hero-figure-name">{focus.name}</span>
            <span className="muted">
              {focusTeam ? `Building first, for ${focusTeam.name}` : "Building first"}
            </span>
          </span>
        </Link>
      ) : null}
    </section>
  );
}

/* ---------- teams being built ---------- */

/** Marks a building team good enough for now; the next run gives its slot to the next team. */
function SatisfiedButton({ team }: { team: TeamSnapshot }) {
  const { settings, readOnly, updateTeamSettings } = usePlanner();
  const [note, setNote] = useState("");
  if (readOnly) return null;
  const marked = teamPin(findTeamSettings(settings, team)) === "satisfied";
  const toggle = async () => {
    // Undo before a run goes back to auto-pilot; Resume on the Teams page pins it active.
    const ok = await updateTeamSettings(team.key, teamPinInput(marked ? "auto" : "satisfied"));
    if (!ok) setNote("Couldn't save that. Check that the planner API is running.");
    else if (marked) setNote("Back to building from the next run.");
    else setNote("Satisfied from the next run. The next team in line takes its slot.");
  };
  return (
    <div className="build-team-actions">
      <button type="button" className="button button-quiet" aria-pressed={marked} onClick={() => void toggle()}>
        {marked ? "Undo satisfied" : "Mark satisfied"}
      </button>
      {/* A live region rather than role="status": that role is the stale-plan banner's. */}
      <p className="build-team-note" aria-live="polite">
        {note}
      </p>
    </div>
  );
}

function BuildTeamCard({ team, first }: { team: TeamSnapshot; first: boolean }) {
  const { index } = usePlanner();
  const plan = teamPlan(team, index);
  const ready = team.readiness_pct;
  return (
    <li className="build-team">
      <p className="run-kind">{first ? "Building first" : "Also building"}</p>
      <h3 className="build-team-name">{team.name}</h3>
      <p className="build-team-figures">
        {ready !== null ? (
          <>
            <span className="num">{ready}%</span> ready,{" "}
          </>
        ) : null}
        {plan.left === 0 ? "nothing left to farm" : `${plan.left} thing${plan.left === 1 ? "" : "s"} left`}
      </p>
      <ul className="build-team-members">
        {plan.members.map(({ member, plan: work, pct }, i) => (
          <li key={`${member.name}-${i}`} style={elementVar(member.character?.roster?.element)}>
            <Avatar char={member.character} name={member.name} size="sm" />
            <span className="build-member-name">{member.name}</span>
            <span className="build-member-bar" aria-hidden="true">
              <span style={{ inlineSize: `${pct ?? 0}%` }} />
            </span>
            <span className="build-member-status">
              {member.missing ? "Not owned" : work.left === 0 ? "Done" : `${work.left} left`}
            </span>
          </li>
        ))}
      </ul>
      <SatisfiedButton team={team} />
    </li>
  );
}

/** The teams being built, focus team first, with what each member has left. */
function BuildingNow({ teams, mode }: { teams: TeamSnapshot[]; mode: ResinMode }) {
  if (teams.length === 0) return null;
  const split =
    teams.length < 2
      ? ""
      : mode === "finish_first"
        ? "The first team gets the resin; the next one gets what it can't use. "
        : "These teams share today's resin. ";
  return (
    <section className="today-section" aria-labelledby="building-heading">
      <div className="section-head">
        <h2 id="building-heading">Building now</h2>
        <p className="muted">
          {split}
          <Link to="/teams">See the full build plan</Link>
        </p>
      </div>
      <ul className="build-teams">
        {teams.map((team, i) => (
          <BuildTeamCard key={team.key} team={team} first={i === 0} />
        ))}
      </ul>
    </section>
  );
}

/* ---------- resin mode ---------- */

const RESIN_MODES: readonly ResinMode[] = ["balanced", "finish_first"];

const RESIN_MODE_LABEL: Record<ResinMode, string> = {
  balanced: "Balanced",
  finish_first: "Finish first team",
};

const RESIN_MODE_HINT: Record<ResinMode, string> = {
  balanced: "Every character you're building gets some resin each day.",
  finish_first:
    "One team at a time: its main DPS first, then the rest of the team, artifacts last. What it can't use goes to the next team.",
};

/** Picks how the next run splits resin between the building teams (stored in D1). */
function ResinModeControl({ planned }: { planned: ResinMode }) {
  const { settings, readOnly, updateResinMode } = usePlanner();
  const [failed, setFailed] = useState(false);
  const chosen = settings.resin_mode ?? "balanced";
  const choose = async (mode: ResinMode) => {
    if (mode === chosen) return;
    setFailed(!(await updateResinMode(mode)));
  };
  const note = failed
    ? "Couldn't save that. Check that the planner API is running."
    : chosen !== planned
      ? `Today's plan is ${RESIN_MODE_LABEL[planned]}. ${RESIN_MODE_LABEL[chosen]} starts from the next plan: press Re-plan.`
      : RESIN_MODE_HINT[chosen];
  return (
    <div className="resin-mode">
      {readOnly ? (
        <p className="resin-mode-current">Planned {RESIN_MODE_LABEL[planned].toLowerCase()}.</p>
      ) : (
        <div className="segmented" role="group" aria-label="How resin is split between the teams">
          {RESIN_MODES.map((mode) => (
            <button key={mode} type="button" aria-pressed={chosen === mode} onClick={() => void choose(mode)}>
              {RESIN_MODE_LABEL[mode]}
            </button>
          ))}
        </div>
      )}
      <p className="resin-mode-note" aria-live="polite">
        {note}
      </p>
    </div>
  );
}

/* ---------- tasks ---------- */

/** Who a run or pickup is for, what it levels up, and their team. */
function Reasons({ reasons }: { reasons: MaterialReasonSnapshot[] | undefined }) {
  const shown = visibleReasons(reasons);
  if (shown.length === 0) return null;
  return (
    <ul className="task-reasons">
      {shown.map((reason) => (
        <li key={`${reason.hoyo_id ?? ""}:${reason.name}`}>
          {reasonText(reason)}
          {reason.team ? <span className="task-reason-team"> Â· {reason.team}</span> : null}
        </li>
      ))}
    </ul>
  );
}

function TickButton({ done, label, onToggle }: { done: boolean; label: string; onToggle: () => void }) {
  return (
    <button
      type="button"
      className="tick"
      aria-pressed={done}
      aria-label={done ? `Mark ${label} as not done` : `Mark ${label} as done`}
      onClick={onToggle}
    >
      <Icon name="check" width={20} height={20} />
    </button>
  );
}

function RunCard({
  step,
  done,
  onToggle,
  availability,
}: {
  step: ResinStepSnapshot;
  done: boolean;
  onToggle: () => void;
  availability: StepAvailability;
}) {
  const { index } = usePlanner();
  const lead = index.byName(step.characters[0]);
  const runsText = `${step.runs} run${step.runs === 1 ? "" : "s"}`;
  const closed = !availability.open;
  const classes = ["run-card", done ? "is-done" : "", closed ? "is-closed" : ""].filter(Boolean);
  return (
    <li className={classes.join(" ")} style={elementVar(lead?.roster?.element)}>
      <div className="run-icon">
        <Img src={step.icon} alt="" fallback={<span className="run-icon-blank" />} />
      </div>
      <div className="run-body">
        {closed ? (
          <p className="run-kind run-closed">
            <Icon name="clock" width={14} height={14} />
            Closed today
            {availability.nextOpen ? `, opens ${availability.nextOpen}` : ""}
          </p>
        ) : (
          <p className="run-kind">{categoryLabel(step.category)}</p>
        )}
        <h3 className="run-title">{step.source}</h3>
        <p className="run-detail">
          {runsText} for <strong>{step.materials.join(", ") || "materials"}</strong>
          {step.short_by_total !== null ? <>, {step.short_by_total} still needed</> : null}
        </p>
        <Reasons reasons={step.reasons} />
        <div className="run-foot">
          <span className="run-cost">
            <span className="num">{step.total_resin}</span> resin
            {step.condensed_runs > 0 ? (
              <span className="muted">
                {" "}
                with {step.condensed_runs} condensed
              </span>
            ) : null}
          </span>
          <AvatarStack names={step.characters} resolve={index.byName} />
        </div>
      </div>
      {closed && !done ? (
        <span className="tick-spacer" aria-hidden="true" />
      ) : (
        <TickButton done={done} label={step.source} onToggle={onToggle} />
      )}
    </li>
  );
}

/** "Mondstadt" for a map route, "From Ruin Hunter" for an enemy drop. */
function pickupWhere(task: BudgeterOverworldTask): string {
  if (/^map:/i.test(task.source)) return task.region ?? "On the map";
  const from = task.source ? `From ${task.source}` : "";
  return [from, task.region ? `in ${task.region}` : ""].filter(Boolean).join(" ");
}

function PickupRow({
  task,
  done,
  onToggle,
  respawn,
  tz,
}: {
  task: BudgeterOverworldTask;
  done: boolean;
  onToggle: () => void;
  /** When it's back, or null when it's there now (or the timer is unknown). */
  respawn: string | null;
  tz: string;
}) {
  const { index } = usePlanner();
  return (
    <li className={`pickup${done ? " is-done" : ""}`}>
      <span className="pickup-icon">
        <Img src={task.safeIcon} alt="" fallback={<span className="run-icon-blank" />} />
      </span>
      <div className="pickup-body">
        <p className="pickup-title">{task.name}</p>
        <p className="pickup-where">
          {task.shortBy !== null ? <span className="pickup-need">{task.shortBy} needed</span> : null}
          <span>
            {pickupWhere(task)}
            {respawn ? `. Respawns ${formatInTimeZone(respawn, tz)}` : ""}
          </span>
        </p>
        <Reasons reasons={task.reasons} />
      </div>
      <AvatarStack names={task.characters} resolve={index.byName} max={3} />
      {task.safeMapLink ? (
        <a
          className="icon-button"
          href={task.safeMapLink}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open ${task.name} on the interactive map`}
        >
          <Icon name="map" />
        </a>
      ) : (
        <span className="icon-button-spacer" aria-hidden="true" />
      )}
      <TickButton done={done} label={task.name} onToggle={onToggle} />
    </li>
  );
}

/* ---------- page ---------- */

export function TodayPage() {
  const { snapshot, characters, ticks, setTick, isDemo, readOnly, settings, recordCollection } =
    usePlanner();
  const focus = focusCharacter(characters);
  useScene(focus);
  const now = useNow(30_000);

  const pickups = useMemo(
    () => (snapshot ? buildOverworldTasks(snapshot.resin_plan.overworld_tasks, snapshot.materials) : []),
    [snapshot],
  );
  const today = snapshot ? liveServerDay(snapshot.server_day, snapshot.next_reset_utc, now) : "";
  const alsoOpen = useMemo(() => {
    if (!snapshot) return [];
    const planned = new Set(snapshot.resin_plan.steps.flatMap((s) => s.materials));
    return farmableToday(snapshot.materials, today).filter((m) => !planned.has(m.name));
  }, [snapshot, today]);

  if (!snapshot) return null;
  // The demo snapshot is old by design; only a live plan can go stale.
  const behind = isDemo ? 0 : resetsSince(snapshot.next_reset_utc, now);
  const plan = snapshot.resin_plan;
  const planDay = serverWeekdayName(snapshot.server_day);

  // A plan made before the last reset can hold runs for domains that are closed today.
  const runs = plan.steps
    .map((step) => ({
      step,
      availability: behind > 0
        ? stepAvailability(step, snapshot.materials, today)
        : { open: true, nextOpen: null },
    }))
    .sort((a, b) => Number(b.availability.open) - Number(a.availability.open));
  const closedKeys = new Set(
    runs.filter((run) => !run.availability.open).map((run) => runTaskKey(run.step.key)),
  );
  const closedCount = closedKeys.size;

  const keys = todayTaskKeys(snapshot).filter((key) => !closedKeys.has(key));
  const doneCount = keys.filter((k) => ticks[k]).length;
  const generatedMs = Date.parse(snapshot.generated_at);
  const chips = buildDailyChips(snapshot.notes, {
    resetsSince: behind,
    elapsedSeconds: isDemo || !Number.isFinite(generatedMs) ? 0 : (now - generatedMs) / 1000,
  });
  const pickupGroups = groupPickups(pickups);

  return (
    <div className="today">
      {behind > 0 ? (
        <div className="banner banner-warn banner-stale" role="status">
          <Icon name="clock" width={22} height={22} />
          <div>
            <p className="banner-title">
              {behind === 1 ? `This is ${planDay}'s plan` : `This plan is ${behind} days old`}
            </p>
            <p>
              {closedCount > 0
                ? `${closedCount === 1 ? "One run is" : `${closedCount} runs are`} for a domain that's closed today, so ${closedCount === 1 ? "it's" : "they're"} greyed out. `
                : ""}
              Run <code>gplanner run</code> to plan {serverWeekdayName(today)}.
            </p>
          </div>
        </div>
      ) : null}

      <TodayHero
        snapshot={snapshot}
        doneCount={doneCount}
        totalCount={keys.length}
        chips={chips}
        chipsFrom={behind > 0 ? planDay : null}
      />

      <BuildingNow teams={buildingTeams(snapshot.teams, characters)} mode={plan.mode ?? "balanced"} />

      <section className="today-section" aria-labelledby="spend-heading">
        <div className="section-head">
          <h2 id="spend-heading">Spend your resin</h2>
          <p className="muted">
            {plan.allocated_resin} of {plan.budget.total_available} resin planned
            {plan.total_condensed > 0 ? `, ${plan.total_condensed} condensed to craft` : ""}.
          </p>
        </div>
        <ResinModeControl planned={plan.mode ?? "balanced"} />
        {runs.length === 0 ? (
          <p className="empty">Nothing to spend resin on today. Your builds have what they need.</p>
        ) : (
          <ol className="run-list">
            {runs.map(({ step, availability }) => {
              const key = runTaskKey(step.key);
              return (
                <RunCard
                  key={step.key}
                  step={step}
                  availability={availability}
                  done={Boolean(ticks[key])}
                  onToggle={() => setTick(key, !ticks[key])}
                />
              );
            })}
          </ol>
        )}
        {plan.deferred_weekly_bosses.length > 0 ? (
          <p className="muted note">
            Weekly bosses left for later this week: {plan.deferred_weekly_bosses.join(", ")}.
          </p>
        ) : null}
      </section>

      <section className="today-section" aria-labelledby="free-heading">
        <div className="section-head">
          <h2 id="free-heading">Free pickups</h2>
          <p className="muted">No resin needed. Grab these while you're out in the world.</p>
        </div>
        {pickupGroups.length === 0 ? (
          <p className="empty">No overworld materials needed right now.</p>
        ) : (
          <div className="pickup-groups">
            {pickupGroups.map((group) => (
              <section key={group.key} className="pickup-group" aria-labelledby={`pickups-${group.key}`}>
                <div className="pickup-group-head">
                  <h3 id={`pickups-${group.key}`}>{group.title}</h3>
                  <p className="muted">{group.hint}</p>
                </div>
                <ul className="pickup-list">
                  {group.tasks.map((task) => {
                    const key = pickupTaskKey(task.itemKey);
                    const timed = tracksRespawn(task);
                    const collectedAt = timed
                      ? (findCollection(settings, task.itemKey)?.collected_at ?? null)
                      : null;
                    const toggle = () => {
                      const done = !ticks[key];
                      setTick(key, done);
                      if (timed && !readOnly) {
                        void recordCollection(task.itemKey, done ? new Date().toISOString() : null);
                      }
                    };
                    return (
                      <PickupRow
                        key={key}
                        task={task}
                        tz={snapshot.local_tz}
                        respawn={respawnAt(task.backAtUtc, collectedAt, snapshot.respawn_hours, now)}
                        done={Boolean(ticks[key])}
                        onToggle={toggle}
                      />
                    );
                  })}
                </ul>
              </section>
            ))}
          </div>
        )}
      </section>

      {alsoOpen.length > 0 ? (
        <section className="today-section" aria-labelledby="open-heading">
          <div className="section-head">
            <h2 id="open-heading">Also open today</h2>
            <p className="muted">Domains on rotation today for things you're short on.</p>
          </div>
          <ul className="open-strip">
            {alsoOpen.map((mat) => (
              <li key={itemKeyOf(mat)}>
                <Img src={mat.icon} alt="" />
                <span>
                  <span className="open-name">{mat.name}</span>
                  <span className="muted">{mat.short_by} needed</span>
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
