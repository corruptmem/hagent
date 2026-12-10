import { Link, useNavigate } from "@tanstack/react-router";
import type { HarnessDescriptor } from "../../api/types";
import { Icon, usePhoneLayout, type IconName } from "../../components/ui";
import type { SettingsPage } from "./pages";
import { GENERAL } from "./scopes";

/** One category of the sidebar: General or an agent type. */
export interface SettingsGroup {
  scope: string;
  title: string;
  harness: HarnessDescriptor | undefined;
  pages: readonly SettingsPage[];
}

/** The icon of an agent type, by the screen that only this type has. */
const TAB_ICONS: Readonly<Record<string, IconName>> = {
  repository: "code",
  pipeline: "nodes",
  machine: "monitor",
};

function groupIcon(group: SettingsGroup): IconName {
  if (group.scope === GENERAL) return "sliders";
  for (const tab of group.harness?.tabs ?? []) {
    const icon = TAB_ICONS[tab];
    if (icon) return icon;
  }
  return "agents";
}

/** The categories and pages of the settings. On a phone, one selector
 * takes the place of the list. */
export function Sidebar({
  groups,
  scope,
  page,
}: {
  groups: readonly SettingsGroup[];
  scope: string;
  page: string;
}) {
  const navigate = useNavigate();
  if (usePhoneLayout()) {
    return (
      <nav className="settings-nav" aria-label="Settings">
        <select
          aria-label="Settings page"
          value={`${scope}/${page}`}
          onChange={(e) => {
            const [nextScope = "", nextPage = ""] = e.target.value.split("/");
            void navigate({
              to: "/settings/$scope/$page",
              params: { scope: nextScope, page: nextPage },
            });
          }}
        >
          {groups.flatMap((group) =>
            group.pages.map((p) => (
              <option
                key={`${group.scope}/${p.id}`}
                value={`${group.scope}/${p.id}`}
              >
                {group.title} · {p.title}
              </option>
            )),
          )}
        </select>
      </nav>
    );
  }
  return (
    <nav className="settings-nav" aria-label="Settings">
      {groups.map((group) => (
        <div
          key={group.scope}
          className="settings-group"
          role="group"
          aria-label={group.title}
        >
          <div className="settings-group-title" aria-hidden="true">
            <Icon name={groupIcon(group)} />
            {group.title}
          </div>
          {group.pages.map((p) => {
            const current = group.scope === scope && p.id === page;
            return (
              <Link
                key={p.id}
                to="/settings/$scope/$page"
                params={{ scope: group.scope, page: p.id }}
                className="settings-link"
                aria-current={current ? "page" : undefined}
              >
                {p.title}
              </Link>
            );
          })}
        </div>
      ))}
    </nav>
  );
}
