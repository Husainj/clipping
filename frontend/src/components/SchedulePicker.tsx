"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { fmtWhen } from "@/lib/api";

const MIN_LEAD_S = 15 * 60; // YouTube needs the time in the future; leave room for the upload
const MAX_AHEAD_DAYS = 180;
const STEP_MIN = 15;
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

interface Props {
  value: number | null; // unix seconds; null = publish right away
  onChange: (ts: number | null) => void;
  slots: number[]; // suggested free slots (unix seconds)
}

const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const sameDay = (a: Date, b: Date) =>
  a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
const at = (day: Date, minutes: number) =>
  Math.round(new Date(day.getFullYear(), day.getMonth(), day.getDate(), 0, minutes).getTime() / 1000);
const timeLabel = (minutes: number) =>
  new Date(2000, 0, 1, 0, minutes).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });

function relative(ts: number, now: number): string {
  const mins = Math.round((ts - now) / 60);
  if (mins < 60) return `in ${mins} min`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `in ${hours} h ${mins % 60 ? `${mins % 60} min` : ""}`.trim();
  const days = Math.floor(hours / 24);
  return `in ${days} day${days > 1 ? "s" : ""}${hours % 24 ? ` ${hours % 24} h` : ""}`;
}

export function SchedulePicker({ value, onChange, slots }: Props) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now() / 1000), 30_000);
    return () => clearInterval(t);
  }, []);

  const selected = value != null ? new Date(value * 1000) : null;
  const selectedMinutes = selected ? selected.getHours() * 60 + selected.getMinutes() : null;
  const today = startOfDay(new Date(now * 1000));
  const lastDay = new Date(today.getFullYear(), today.getMonth(), today.getDate() + MAX_AHEAD_DAYS);
  const earliest = now + MIN_LEAD_S;

  const [month, setMonth] = useState(() => {
    const d = selected ?? new Date();
    return new Date(d.getFullYear(), d.getMonth(), 1);
  });
  const [open, setOpen] = useState(value != null);

  // Days shown in the month grid (weeks start on Monday), padded with blanks.
  const cells = useMemo(() => {
    const first = new Date(month.getFullYear(), month.getMonth(), 1);
    const pad = (first.getDay() + 6) % 7;
    const days = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate();
    return [
      ...Array.from({ length: pad }, () => null),
      ...Array.from({ length: days }, (_, i) => new Date(month.getFullYear(), month.getMonth(), i + 1)),
    ];
  }, [month]);

  const day = selected ? startOfDay(selected) : null;
  const times = useMemo(() => Array.from({ length: (24 * 60) / STEP_MIN }, (_, i) => i * STEP_MIN), []);
  const dayHasTime = (d: Date) => at(d, 24 * 60 - STEP_MIN) >= earliest;
  const dayDisabled = (d: Date) => d < today || d > lastDay || !dayHasTime(d);

  function pickDay(d: Date) {
    // Keep the chosen time of day if possible, else 6 PM, else the first time that's far enough ahead.
    const wanted = selectedMinutes ?? 18 * 60;
    let ts = at(d, wanted);
    if (ts < earliest) {
      const first = times.find((m) => at(d, m) >= earliest);
      if (first == null) return;
      ts = at(d, Math.max(first, wanted));
    }
    onChange(ts);
  }

  function pickTime(minutes: number) {
    onChange(at(day ?? today, minutes));
  }

  // Scroll the time list so the chosen time is visible.
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>("[data-selected=true]")?.scrollIntoView({ block: "center" });
  }, [open, value]);

  const firstSlot = slots.find((t) => t >= earliest);
  const canPrev = new Date(month.getFullYear(), month.getMonth(), 0) >= today;
  const canNext = new Date(month.getFullYear(), month.getMonth() + 1, 1) <= lastDay;
  const tooSoon = value != null && value < earliest;

  const chip = (active: boolean) =>
    `rounded-lg border px-3 py-1.5 text-sm transition ${
      active ? "border-violet-400 bg-violet-500/20" : "border-white/15 hover:border-white/40"
    }`;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={chip(value == null && !open)}
          onClick={() => {
            setOpen(false);
            onChange(null);
          }}
        >
          Publish now
        </button>
        <button
          type="button"
          className={chip(open || value != null)}
          onClick={() => {
            setOpen(true);
            if (value == null && firstSlot) {
              onChange(firstSlot);
              const d = new Date(firstSlot * 1000);
              setMonth(new Date(d.getFullYear(), d.getMonth(), 1));
            }
          }}
        >
          📅 Schedule
        </button>
      </div>

      {(open || value != null) && (
        <div className="rounded-2xl border border-white/10 bg-white/[0.03] p-4">
          {slots.length > 0 && (
            <div className="mb-4 flex flex-wrap items-center gap-2">
              <span className="text-xs text-white/40">Free slots:</span>
              {slots.map((t) => (
                <button
                  key={t}
                  type="button"
                  className={chip(value === t)}
                  onClick={() => {
                    onChange(t);
                    const d = new Date(t * 1000);
                    setMonth(new Date(d.getFullYear(), d.getMonth(), 1));
                  }}
                >
                  {fmtWhen(t)}
                </button>
              ))}
            </div>
          )}

          <div className="grid gap-6 sm:grid-cols-[300px_170px]">
            {/* calendar */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <button
                  type="button"
                  aria-label="Previous month"
                  disabled={!canPrev}
                  onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}
                  className="rounded-lg px-2 py-1 text-lg hover:bg-white/10 disabled:opacity-20"
                >
                  ‹
                </button>
                <span className="text-sm font-semibold">
                  {month.toLocaleDateString(undefined, { month: "long", year: "numeric" })}
                </span>
                <button
                  type="button"
                  aria-label="Next month"
                  disabled={!canNext}
                  onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}
                  className="rounded-lg px-2 py-1 text-lg hover:bg-white/10 disabled:opacity-20"
                >
                  ›
                </button>
              </div>
              <div className="grid grid-cols-7 gap-1 text-center text-xs text-white/40">
                {WEEKDAYS.map((w) => (
                  <span key={w} className="py-1">
                    {w}
                  </span>
                ))}
              </div>
              <div className="grid grid-cols-7 gap-1">
                {cells.map((d, i) =>
                  d == null ? (
                    <span key={`b${i}`} />
                  ) : (
                    <button
                      key={d.toISOString()}
                      type="button"
                      disabled={dayDisabled(d)}
                      onClick={() => pickDay(d)}
                      className={`h-9 rounded-lg text-sm transition disabled:cursor-not-allowed disabled:opacity-25 ${
                        day && sameDay(d, day)
                          ? "bg-violet-500 font-semibold text-white"
                          : sameDay(d, today)
                            ? "border border-violet-400/60 hover:bg-white/10"
                            : "hover:bg-white/10"
                      }`}
                    >
                      {d.getDate()}
                    </button>
                  ),
                )}
              </div>
            </div>

            {/* time */}
            <div className="flex flex-col">
              <span className="mb-2 text-sm font-semibold">Time</span>
              <div ref={listRef} className="h-52 space-y-1 overflow-y-auto pr-1">
                {times.map((m) => {
                  const ts = at(day ?? today, m);
                  const disabled = ts < earliest;
                  const active = selectedMinutes === m;
                  return (
                    <button
                      key={m}
                      type="button"
                      data-selected={active}
                      disabled={disabled}
                      onClick={() => pickTime(m)}
                      className={`block w-full rounded-lg px-3 py-1.5 text-left text-sm transition disabled:hidden ${
                        active ? "bg-violet-500 font-semibold text-white" : "hover:bg-white/10"
                      }`}
                    >
                      {timeLabel(m)}
                    </button>
                  );
                })}
              </div>
              <label className="mt-2 text-xs text-white/40">
                Exact time
                <input
                  type="time"
                  value={
                    selected
                      ? `${String(selected.getHours()).padStart(2, "0")}:${String(selected.getMinutes()).padStart(2, "0")}`
                      : ""
                  }
                  onChange={(e) => {
                    const [h, mm] = e.target.value.split(":").map(Number);
                    if (!Number.isNaN(h) && !Number.isNaN(mm)) pickTime(h * 60 + mm);
                  }}
                  className="mt-1 w-full rounded-lg border border-white/15 bg-white/5 px-2 py-1.5 text-sm text-white outline-none [color-scheme:dark]"
                />
              </label>
            </div>
          </div>

          <p className={`mt-4 text-sm ${tooSoon ? "text-red-400" : "text-white/70"}`}>
            {value == null
              ? "Pick a day and a time."
              : tooSoon
                ? "That's less than 15 minutes from now. Pick a later time."
                : `Goes public ${fmtWhen(value)} (${relative(value, now)}). It uploads now as Private and YouTube publishes it then, even if your Mac is off.`}
          </p>
        </div>
      )}
    </div>
  );
}
