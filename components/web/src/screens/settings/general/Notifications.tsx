import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { haUsersQuery, notifyServicesQuery } from "../../../api/queries";
import type {
  HaUser,
  HaUsers,
  NotifyServices,
  PinNotifySettings,
  ScopedSettings,
} from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Icon, Loading } from "../../../components/ui";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { HiddenHelp, SettingCard } from "../parts";
import { usePatch } from "../usePatch";
import { DeviceNotices } from "./DeviceNotices";

const PREFIX = "notify.";
const SIDEBAR_SERVICE = "persistent_notification";

/** A person or a notify service that gets the pin notices. */
interface Target {
  kind: "person" | "service";
  /** The user ID, or the service name without `notify.`. */
  id: string;
  name: string;
  detail: string;
}

function personTarget(user: HaUser): Target {
  return {
    kind: "person",
    id: user.id,
    name: user.name,
    detail: user.person ? "Person · their phones" : "No person in HA",
  };
}

function serviceTarget(id: string): Target {
  return {
    kind: "service",
    id,
    name: PREFIX + id,
    detail:
      id === SIDEBAR_SERVICE ? "Notify service · HA sidebar" : "Notify service",
  };
}

function sameTarget(a: Target, b: Target): boolean {
  return a.kind === b.kind && a.id === b.id;
}

function matches(target: Target, query: string): boolean {
  return target.name.toLowerCase().includes(query.toLowerCase());
}

/** The error when HA gives no people or no notify services. A list from
 * the cache of the app is good enough. */
function listsProblem(
  users: HaUsers | undefined,
  services: NotifyServices | undefined,
): string | undefined {
  const noPeople = !users || users.source === null;
  const noServices =
    !services || (services.stale && services.services.length === 0);
  if (noPeople && noServices) return NOTES.notifyNoLists;
  if (noPeople) return NOTES.notifyNoPeople;
  if (noServices) return NOTES.notifyNoServices;
  return undefined;
}

/** General > Notifications: this device (TASK-267.4), and who gets a notice
 * through HA (TASK-158). */
export function Notifications({ data }: { data: ScopedSettings }) {
  return (
    <>
      <DeviceNotices />
      <HaNotices data={data} />
    </>
  );
}

function HaNotices({ data }: { data: ScopedSettings }) {
  const users = useQuery(haUsersQuery());
  const services = useQuery(notifyServicesQuery());
  if (users.isPending || services.isPending) return <Loading />;
  const problem = listsProblem(users.data, services.data);
  return (
    <>
      <ErrorMessage error={problem ? new Error(problem) : null} />
      <PinNotices
        key={JSON.stringify(data.settings.pin_notify)}
        data={data}
        users={users.data?.users ?? []}
        allUsers={users.data?.source === "auth"}
        services={services.data?.services ?? []}
        complete={problem === undefined}
      />
    </>
  );
}

function PinNotices({
  data,
  users,
  allUsers,
  services,
  complete,
}: {
  data: ScopedSettings;
  users: HaUser[];
  /** `users` holds every user of HA, so a user that is not in it is gone. */
  allUsers: boolean;
  services: string[];
  /** HA gave both lists, so a search with no match is a true answer. */
  complete: boolean;
}) {
  const patch = usePatch();
  const listLabel = useId();
  const stored = data.settings.pin_notify ?? data.defaults.pin_notify;
  const [value, setValue] = useState<PinNotifySettings>({
    users: stored?.users ?? [],
    services: stored?.services ?? [],
  });
  // A stored target that HA no longer has stays in the list, so that the
  // operator can remove it.
  const targets: Target[] = [
    ...value.users.map((id): Target => {
      const user = users.find((u) => u.id === id);
      return user
        ? personTarget(user)
        : {
            kind: "person",
            id,
            name: id,
            detail: allUsers ? "Unknown user" : "User",
          };
    }),
    ...value.services.map(serviceTarget),
  ];
  // A user with no person entity is the account of a service or of an
  // integration: it has no phone, so the search does not offer it.
  const offers = [
    ...users.filter((u) => u.person).map(personTarget),
    ...services.map((s) =>
      serviceTarget(s.startsWith(PREFIX) ? s.slice(PREFIX.length) : s),
    ),
  ].filter((t) => !targets.some((other) => sameTarget(other, t)));
  const change = (target: Target, add: boolean) => {
    const field = target.kind === "person" ? "users" : "services";
    setValue({
      ...value,
      [field]: add
        ? [...value[field], target.id]
        : value[field].filter((id) => id !== target.id),
    });
  };
  const dirty =
    value.users.join() !== (stored?.users ?? []).join() ||
    value.services.join() !== (stored?.services ?? []).join();
  return (
    <SettingCard
      title={SECTION.pinNotify.title}
      help={SECTION.pinNotify.intro}
      save={{
        dirty,
        busy: patch.isPending,
        error: patch.error,
        onSave: () => {
          patch.mutate({ pin_notify: value });
        },
      }}
    >
      <div className="field setting-field">
        <span className="setting-label" id={listLabel}>
          {NOTES.notifyTargets}
        </span>
        {targets.length ? (
          <ul className="target-list" aria-labelledby={listLabel}>
            {targets.map((target) => (
              <li key={`${target.kind}.${target.id}`}>
                <TargetFace target={target} />
                <button
                  type="button"
                  className="icon-button"
                  aria-label={`Remove ${target.name}`}
                  title="Remove"
                  onClick={() => {
                    change(target, false);
                  }}
                >
                  <Icon name="trash" size={15} />
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="target-empty">{NOTES.notifyEmpty}</p>
        )}
        <TargetSearch
          offers={offers}
          complete={complete}
          onAdd={(target) => {
            change(target, true);
          }}
        />
        <HiddenHelp path="pin_notify.users" defaultText="none" />
        <HiddenHelp path="pin_notify.services" defaultText="none" />
      </div>
    </SettingCard>
  );
}

function TargetFace({ target }: { target: Target }) {
  return (
    <>
      <span className={`target-mark target-${target.kind}`} aria-hidden="true">
        {target.kind === "person" ? (
          target.name.slice(0, 1).toUpperCase()
        ) : (
          <Icon name="bell" size={15} />
        )}
      </span>
      <span className="target-text">
        <span className="target-name">{target.name}</span>
        <span className="target-detail">{target.detail}</span>
      </span>
    </>
  );
}

/** The search box with the list of matches. The arrow keys move in the
 * list, Enter adds the marked match and Escape clears the search. */
function TargetSearch({
  offers,
  complete,
  onAdd,
}: {
  offers: Target[];
  complete: boolean;
  onAdd: (target: Target) => void;
}) {
  const id = useId();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const text = query.trim();
  const found = text ? offers.filter((t) => matches(t, text)) : [];
  const marked = Math.min(active, found.length - 1);
  const search = (next: string) => {
    setQuery(next);
    setActive(0);
  };
  const add = (target: Target | undefined) => {
    if (!target) return;
    onAdd(target);
    search("");
  };
  return (
    <div className="target-search">
      <input
        type="text"
        role="combobox"
        autoComplete="off"
        aria-label={NOTES.notifySearch}
        aria-describedby="pin_notify.users-help pin_notify.services-help"
        aria-expanded={found.length > 0}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-activedescendant={
          found.length ? `${id}-${String(marked)}` : undefined
        }
        placeholder={`${NOTES.notifySearch}…`}
        value={query}
        onChange={(e) => {
          search(e.target.value);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            add(found[marked]);
          } else if (e.key === "Escape" && query) {
            e.preventDefault();
            search("");
          } else if (e.key === "ArrowDown" && found.length) {
            e.preventDefault();
            setActive((marked + 1) % found.length);
          } else if (e.key === "ArrowUp" && found.length) {
            e.preventDefault();
            setActive((marked + found.length - 1) % found.length);
          }
        }}
      />
      {found.length ? (
        <ul
          className="target-matches"
          role="listbox"
          id={`${id}-list`}
          aria-label="Matches"
        >
          {found.map((target, index) => (
            // The input keeps the focus and handles the keys.
            <li
              key={`${target.kind}.${target.id}`}
              id={`${id}-${String(index)}`}
              role="option"
              aria-selected={index === marked}
              onMouseDown={(e) => {
                e.preventDefault();
              }}
              onClick={() => {
                add(target);
              }}
            >
              <TargetFace target={target} />
              <span className="target-add" aria-hidden="true">
                Add
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {text && !found.length && complete ? (
        <p className="target-empty" role="status">
          {NOTES.notifyNoMatch}
        </p>
      ) : null}
    </div>
  );
}
