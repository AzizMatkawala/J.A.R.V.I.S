"""Apple Calendar & Reminders CLI and Python interface via safe parameterized JXA."""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
from typing import Any


def _run_jxa(script: str, payload: dict[str, Any] | None = None, timeout: float = 25.0) -> Any:
    cmd = ["/usr/bin/osascript", "-l", "JavaScript", "-e", script]
    if payload is not None:
        cmd.append(json.dumps(payload))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"osascript exited {proc.returncode}"
        raise RuntimeError(err)
    raw = proc.stdout.strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}


def _parse_iso_to_ms(value: str, default_hour: int = 9) -> float:
    raw = value.strip()
    if not raw:
        raise ValueError("Datetime string cannot be empty.")
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        d = datetime.date.fromisoformat(raw)
        dt = datetime.datetime(d.year, d.month, d.day, default_hour, 0, 0).astimezone()
    else:
        norm = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.astimezone()
    return dt.timestamp() * 1000.0


def list_calendars() -> dict[str, Any]:
    """List Apple Calendar names and whether each calendar is writable."""
    js = """
    function run() {
      const app = Application('Calendar');
      const items = [];
      for (const c of app.calendars()) {
        items.push({name: c.name(), writable: !!c.writable()});
      }
      return JSON.stringify({status: 'ok', calendars: items});
    }
    """
    return _run_jxa(js, timeout=15.0)


def list_events(
    days: int = 7,
    calendar_name: str = "",
    start_iso: str = "",
    end_iso: str = "",
    include_readonly: bool = False,
) -> dict[str, Any]:
    """List upcoming Apple Calendar events within a date window."""
    now = datetime.datetime.now().astimezone()
    if start_iso.strip():
        start_ms = _parse_iso_to_ms(start_iso, default_hour=0)
    else:
        start_dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start_ms = start_dt.timestamp() * 1000.0

    if end_iso.strip():
        end_ms = _parse_iso_to_ms(end_iso, default_hour=23)
    else:
        span = max(1, min(365, int(days)))
        end_ms = start_ms + span * 86400 * 1000.0

    js = """
    function run(argv) {
      const args = JSON.parse(argv[0]);
      const app = Application('Calendar');
      const start = new Date(args.start_ms);
      const end = new Date(args.end_ms);
      const wanted = (args.calendar_name || '').trim().toLowerCase();
      const events = [];
      for (const cal of app.calendars()) {
        const cname = cal.name();
        if (wanted) {
          if (cname.toLowerCase() !== wanted) continue;
        } else {
          if (!args.include_readonly && !cal.writable()) continue;
          if (!args.include_readonly && cname === 'Scheduled Reminders') continue;
        }
        try {
          const hits = cal.events.whose({
            _and: [{ startDate: { '>=': start } }, { startDate: { '<=': end } }]
          })();
          for (const ev of hits) {
            events.push({
              uid: ev.uid() || '',
              calendar: cname,
              title: ev.summary() || '(Untitled)',
              start: ev.startDate() ? ev.startDate().toISOString() : '',
              end: ev.endDate() ? ev.endDate().toISOString() : '',
              location: ev.location() || '',
              all_day: !!ev.alldayEvent()
            });
          }
        } catch (e) {}
      }
      events.sort((a, b) => (a.start < b.start ? -1 : a.start > b.start ? 1 : 0));
      return JSON.stringify({status: 'ok', count: events.length, events: events});
    }
    """
    return _run_jxa(
        js,
        {
            "start_ms": start_ms,
            "end_ms": end_ms,
            "calendar_name": calendar_name,
            "include_readonly": bool(include_readonly),
        },
        timeout=35.0,
    )


def create_event(
    title: str,
    start_iso: str,
    end_iso: str = "",
    calendar_name: str = "Calendar",
    location: str = "",
    notes: str = "",
    all_day: bool = False,
) -> dict[str, Any]:
    """Create a new Apple Calendar event cleanly via JXA."""
    clean_title = title.strip()
    if not clean_title:
        return {"error": "Event title cannot be empty."}

    start_ms = _parse_iso_to_ms(start_iso, default_hour=0 if all_day else 9)
    if end_iso.strip():
        end_ms = _parse_iso_to_ms(end_iso, default_hour=23 if all_day else 10)
    else:
        duration_ms = 86400 * 1000.0 if all_day else 3600 * 1000.0
        end_ms = start_ms + duration_ms

    js = """
    function run(argv) {
      const args = JSON.parse(argv[0]);
      const app = Application('Calendar');
      const targetName = (args.calendar_name || 'Calendar').trim().toLowerCase();
      let cal = null;
      for (const c of app.calendars()) {
        if (c.name().toLowerCase() === targetName) { cal = c; break; }
      }
      if (!cal) {
        for (const c of app.calendars()) {
          if (c.writable()) { cal = c; break; }
        }
      }
      if (!cal) throw new Error('No writable Calendar found.');
      const props = {
        summary: args.title,
        startDate: new Date(args.start_ms),
        endDate: new Date(args.end_ms),
        alldayEvent: !!args.all_day
      };
      if (args.location) props.location = args.location;
      if (args.notes) props.description = args.notes;
      const ev = app.Event(props);
      cal.events.push(ev);
      return JSON.stringify({
        status: 'created',
        calendar: cal.name(),
        title: args.title,
        start: props.startDate.toISOString(),
        end: props.endDate.toISOString(),
        location: args.location || '',
        all_day: !!args.all_day
      });
    }
    """
    return _run_jxa(
        js,
        {
            "title": clean_title,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "calendar_name": calendar_name,
            "location": location.strip(),
            "notes": notes.strip(),
            "all_day": bool(all_day),
        },
    )


def delete_event(
    title: str,
    start_iso: str = "",
    calendar_name: str = "",
) -> dict[str, Any]:
    """Delete a matching Apple Calendar event by title (and optional date/calendar)."""
    clean_title = title.strip()
    if not clean_title:
        return {"error": "Event title is required."}
    start_ms = _parse_iso_to_ms(start_iso, default_hour=0) if start_iso.strip() else None

    js = """
    function run(argv) {
      const args = JSON.parse(argv[0]);
      const app = Application('Calendar');
      const needle = args.title.toLowerCase();
      const calFilter = (args.calendar_name || '').trim().toLowerCase();
      for (const cal of app.calendars()) {
        if (!cal.writable()) continue;
        if (calFilter && cal.name().toLowerCase() !== calFilter) continue;
        const hits = cal.events.whose({ summary: { _contains: args.title } })();
        for (const ev of hits) {
          const sum = (ev.summary() || '').toLowerCase();
          if (!sum.includes(needle)) continue;
          if (args.start_ms !== null) {
            const diffDays = Math.abs(ev.startDate().getTime() - args.start_ms) / 86400000;
            if (diffDays > 1.5) continue;
          }
          const info = {
            status: 'deleted',
            calendar: cal.name(),
            title: ev.summary(),
            start: ev.startDate().toISOString()
          };
          cal.events.remove(ev);
          return JSON.stringify(info);
        }
      }
      return JSON.stringify({error: 'No matching writable Calendar event found for: ' + args.title});
    }
    """
    return _run_jxa(
        js,
        {"title": clean_title, "start_ms": start_ms, "calendar_name": calendar_name},
    )


def list_reminders(
    list_name: str = "",
    include_completed: bool = False,
) -> dict[str, Any]:
    """List Apple Reminders items from all or a specific Reminder list."""
    js = """
    function run(argv) {
      const args = JSON.parse(argv[0]);
      const rem = Application('Reminders');
      const wanted = (args.list_name || '').trim().toLowerCase();
      const items = [];
      const lists = [];
      for (const lst of rem.lists()) {
        const lname = lst.name();
        lists.push(lname);
        if (wanted && lname.toLowerCase() !== wanted) continue;
        const rems = args.include_completed
          ? lst.reminders()
          : lst.reminders.whose({ completed: false })();
        for (const r of rems) {
          const due = r.dueDate();
          items.push({
            id: r.id(),
            list: lname,
            title: r.name(),
            completed: !!r.completed(),
            due: due ? due.toISOString() : '',
            priority: r.priority(),
            notes: r.body() || ''
          });
        }
      }
      return JSON.stringify({status: 'ok', lists: lists, count: items.length, reminders: items});
    }
    """
    return _run_jxa(
        js,
        {"list_name": list_name, "include_completed": bool(include_completed)},
        timeout=15.0,
    )


def create_reminder(
    title: str,
    list_name: str = "Reminders",
    due_iso: str = "",
    notes: str = "",
    priority: int = 0,
) -> dict[str, Any]:
    """Create a reminder in Apple Reminders with optional due date, notes, and priority."""
    clean_title = title.strip()
    if not clean_title:
        return {"error": "Reminder title cannot be empty."}
    due_ms = _parse_iso_to_ms(due_iso, default_hour=9) if due_iso.strip() else None

    js = """
    function run(argv) {
      const args = JSON.parse(argv[0]);
      const rem = Application('Reminders');
      const wanted = (args.list_name || 'Reminders').trim().toLowerCase();
      let targetList = rem.defaultList();
      for (const lst of rem.lists()) {
        if (lst.name().toLowerCase() === wanted) { targetList = lst; break; }
      }
      const props = { name: args.title };
      if (args.due_ms !== null) props.dueDate = new Date(args.due_ms);
      if (args.notes) props.body = args.notes;
      if (args.priority) props.priority = args.priority;
      const item = rem.Reminder(props);
      targetList.reminders.push(item);
      return JSON.stringify({
        status: 'created',
        list: targetList.name(),
        title: args.title,
        due: props.dueDate ? props.dueDate.toISOString() : '',
        priority: args.priority || 0
      });
    }
    """
    return _run_jxa(
        js,
        {
            "title": clean_title,
            "list_name": list_name,
            "due_ms": due_ms,
            "notes": notes.strip(),
            "priority": max(0, min(9, int(priority))),
        },
        timeout=15.0,
    )


def complete_reminder(title: str, list_name: str = "") -> dict[str, Any]:
    """Mark an incomplete Apple Reminder as completed by title match."""
    clean_title = title.strip()
    if not clean_title:
        return {"error": "Reminder title is required."}

    js = """
    function run(argv) {
      const args = JSON.parse(argv[0]);
      const rem = Application('Reminders');
      const needle = args.title.toLowerCase();
      const wanted = (args.list_name || '').trim().toLowerCase();
      for (const lst of rem.lists()) {
        if (wanted && lst.name().toLowerCase() !== wanted) continue;
        const open = lst.reminders.whose({ completed: false })();
        for (const r of open) {
          if ((r.name() || '').toLowerCase().includes(needle)) {
            r.completed = true;
            return JSON.stringify({
              status: 'completed',
              list: lst.name(),
              title: r.name()
            });
          }
        }
      }
      return JSON.stringify({error: 'No incomplete reminder matching: ' + args.title});
    }
    """
    return _run_jxa(js, {"title": clean_title, "list_name": list_name}, timeout=15.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apple Calendar & Reminders CLI (jarvis-cal)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("calendars", help="List Apple Calendar names")

    p_ev = sub.add_parser("events", help="List upcoming Apple Calendar events")
    p_ev.add_argument("--days", type=int, default=7)
    p_ev.add_argument("--calendar", default="")
    p_ev.add_argument("--start", default="")
    p_ev.add_argument("--end", default="")
    p_ev.add_argument("--all-calendars", action="store_true")

    p_add_ev = sub.add_parser("add-event", help="Create an Apple Calendar event")
    p_add_ev.add_argument("title")
    p_add_ev.add_argument("--start", required=True, help="ISO 8601 start (e.g. 2026-12-16T14:15:00)")
    p_add_ev.add_argument("--end", default="")
    p_add_ev.add_argument("--calendar", default="Calendar")
    p_add_ev.add_argument("--location", default="")
    p_add_ev.add_argument("--notes", default="")
    p_add_ev.add_argument("--all-day", action="store_true")

    p_del_ev = sub.add_parser("delete-event", help="Delete a Calendar event by title")
    p_del_ev.add_argument("title")
    p_del_ev.add_argument("--start", default="")
    p_del_ev.add_argument("--calendar", default="")

    p_rems = sub.add_parser("reminders", help="List Apple Reminders")
    p_rems.add_argument("--list", default="")
    p_rems.add_argument("--all", action="store_true", help="Include completed reminders")

    p_add_rem = sub.add_parser("remind", help="Create a reminder in Apple Reminders")
    p_add_rem.add_argument("title")
    p_add_rem.add_argument("--list", default="Reminders")
    p_add_rem.add_argument("--due", default="", help="Optional ISO due datetime or YYYY-MM-DD")
    p_add_rem.add_argument("--notes", default="")
    p_add_rem.add_argument("--priority", type=int, default=0)

    p_done = sub.add_parser("done", help="Mark a reminder completed")
    p_done.add_argument("title")
    p_done.add_argument("--list", default="")

    args = parser.parse_args(argv)
    if args.cmd == "calendars":
        out = list_calendars()
    elif args.cmd == "events":
        out = list_events(
            days=args.days,
            calendar_name=args.calendar,
            start_iso=args.start,
            end_iso=args.end,
            include_readonly=args.all_calendars,
        )
    elif args.cmd == "add-event":
        out = create_event(
            title=args.title,
            start_iso=args.start,
            end_iso=args.end,
            calendar_name=args.calendar,
            location=args.location,
            notes=args.notes,
            all_day=args.all_day,
        )
    elif args.cmd == "delete-event":
        out = delete_event(title=args.title, start_iso=args.start, calendar_name=args.calendar)
    elif args.cmd == "reminders":
        out = list_reminders(list_name=args.list, include_completed=args.all)
    elif args.cmd == "remind":
        out = create_reminder(
            title=args.title,
            list_name=args.list,
            due_iso=args.due,
            notes=args.notes,
            priority=args.priority,
        )
    else:
        out = complete_reminder(title=args.title, list_name=args.list)

    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
