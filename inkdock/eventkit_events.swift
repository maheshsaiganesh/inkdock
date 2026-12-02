// Read-only Apple Calendar + Reminders export via EventKit.
//   eventkit_events <start-epoch> <end-epoch>   -> {"events":[...],"reminders":[...],"access":{"events":bool,"reminders":bool}} on stdout
//   eventkit_events --selftest                  -> prints access state and counts only (no titles)
// Needs Calendar (and, for reminders, Reminders) access for the app that launches it;
// Terminal.app is the reliable choice. Never writes anything.
import EventKit
import Foundation

let store = EKEventStore()

func request(_ kind: EKEntityType) -> Bool {
    let sem = DispatchSemaphore(value: 0)
    var ok = false
    if #available(macOS 14.0, *) {
        if kind == .event {
            store.requestFullAccessToEvents { g, _ in ok = g; sem.signal() }
        } else {
            store.requestFullAccessToReminders { g, _ in ok = g; sem.signal() }
        }
    } else {
        store.requestAccess(to: kind) { g, _ in ok = g; sem.signal() }
    }
    _ = sem.wait(timeout: .now() + 120)
    return ok
}

let eventsOK = request(.event)
let remindersOK = request(.reminder)

let args = CommandLine.arguments
let selftest = args.count > 1 && args[1] == "--selftest"

func fetchReminders() -> [EKReminder] {
    let sem = DispatchSemaphore(value: 0)
    var out: [EKReminder] = []
    let pred = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: nil)
    store.fetchReminders(matching: pred) { r in out = r ?? []; sem.signal() }
    _ = sem.wait(timeout: .now() + 60)
    return out
}

if selftest {
    print("calendar access: \(eventsOK ? "granted" : "DENIED")")
    print("reminders access: \(remindersOK ? "granted" : "DENIED")")
    if eventsOK {
        let evs = store.events(matching: store.predicateForEvents(withStart: Date().addingTimeInterval(-86400),
                                                                   end: Date().addingTimeInterval(7 * 86400), calendars: nil))
        print("calendars: \(store.calendars(for: .event).count), events in window: \(evs.count)")
    }
    if remindersOK {
        let r = fetchReminders()
        print("reminder lists: \(store.calendars(for: .reminder).count), incomplete reminders: \(r.count)")
    }
    exit(eventsOK || remindersOK ? 0 : 2)
}

guard eventsOK || remindersOK else {
    FileHandle.standardError.write(Data("Calendar/Reminders access not granted. Run once from Terminal.app and allow access (System Settings > Privacy & Security).\n".utf8))
    exit(2)
}
guard args.count >= 3, let s = Double(args[1]), let e = Double(args[2]) else {
    FileHandle.standardError.write(Data("usage: eventkit_events <start-epoch> <end-epoch>\n".utf8))
    exit(64)
}

var events: [[String: Any]] = []
if eventsOK {
    let evs = store.events(matching: store.predicateForEvents(withStart: Date(timeIntervalSince1970: s),
                                                              end: Date(timeIntervalSince1970: e), calendars: nil))
    for ev in evs {
        if ev.status == .canceled { continue }
        if let me = ev.attendees?.first(where: { $0.isCurrentUser }), me.participantStatus == .declined { continue }
        events.append([
            "title": ev.title ?? "(no title)",
            "start": ev.startDate.timeIntervalSince1970,
            "end": ev.endDate.timeIntervalSince1970,
            "all_day": ev.isAllDay,
            "calendar": ev.calendar.title,
            "location": ev.location ?? "",
        ])
    }
}

var reminders: [[String: Any]] = []
if remindersOK {
    let cal = Calendar.current
    for r in fetchReminders().prefix(300) {
        var due: Any = NSNull()
        var hasTime = false
        if let dc = r.dueDateComponents, let dd = cal.date(from: dc) {
            due = dd.timeIntervalSince1970
            hasTime = dc.hour != nil
        }
        reminders.append([
            "title": r.title ?? "(no title)",
            "due": due,
            "has_time": hasTime,
            "list": r.calendar.title,
            "priority": r.priority,
        ])
    }
}

// "access" says which permissions this run had, so a lost grant is told apart from an empty calendar (older readers ignore the key)
let data = try JSONSerialization.data(withJSONObject: ["events": events, "reminders": reminders,
                                                       "access": ["events": eventsOK, "reminders": remindersOK]], options: [])
FileHandle.standardOutput.write(data)
