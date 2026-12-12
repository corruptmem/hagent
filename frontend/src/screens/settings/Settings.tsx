import { useQuery } from "@tanstack/react-query";
import { Navigate, useParams } from "@tanstack/react-router";
import { useState } from "react";
import { settingsQuery } from "../../api/queries";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Icon, Loading, PageHeader } from "../../components/ui";
import { findHarness, useHarnesses } from "../../harnesses/descriptors";
import { Appearance } from "./general/Appearance";
import { FIRST_PAGE, GENERAL_PAGES, needsDescriptor, pagesOf } from "./pages";
import { ResetAllDialog } from "./ResetAll";
import { HarnessStatus } from "./HarnessStatus";
import { GENERAL, scopeView } from "./scopes";
import { Sidebar, type SettingsGroup } from "./Sidebar";
import { ViewContext } from "./usePatch";

/**
 * The settings area (TASK-231.4): a sidebar with the categories and one
 * page at a time. General holds the settings of the app. Each agent type
 * has a category with its own settings. The API gives the agent types
 * (`scopes`), so the screen names none.
 */
export function Settings() {
  const settings = useQuery(settingsQuery());
  const harnesses = useHarnesses();
  const params: { scope?: string; page?: string } = useParams({
    strict: false,
  });
  const [resetAll, setResetAll] = useState(false);
  const data = settings.data;
  const groups = data?.scopes.map((scope) => {
    const view = scopeView(data, scope);
    const harness = findHarness(harnesses.data, scope.scope);
    const group: SettingsGroup = {
      scope: scope.scope,
      title: scope.scope === GENERAL ? scope.title : `${scope.title} agents`,
      harness,
      pages: pagesOf(view, harness),
    };
    return { ...group, view };
  });
  const group = groups?.find((g) => g.scope === params.scope);
  const page = group?.pages.find((p) => p.id === params.page);
  // An agent type can get one more page when its descriptor arrives. Keep
  // the URL of that page until then, also after a failed request.
  const waiting =
    group !== undefined &&
    !page &&
    needsDescriptor(params.page) &&
    !harnesses.isSuccess;
  if (groups && !page && !waiting) {
    const target = group ?? groups[0];
    const first = target?.pages[0];
    if (target && first) {
      return (
        <Navigate
          to="/settings/$scope/$page"
          params={{ scope: target.scope, page: first.id }}
          replace
        />
      );
    }
  }
  const appearance = params.scope === GENERAL && params.page === FIRST_PAGE;
  return (
    <section className="settings-screen">
      <PageHeader title="Settings" />
      <div className="settings-layout">
        <div className="settings-side">
          <Sidebar
            groups={
              groups ?? [
                {
                  scope: GENERAL,
                  title: "General",
                  harness: undefined,
                  pages: GENERAL_PAGES,
                },
              ]
            }
            scope={params.scope ?? GENERAL}
            page={params.page ?? FIRST_PAGE}
          />
          {data ? (
            <button
              type="button"
              className="danger settings-reset"
              onClick={() => {
                setResetAll(true);
              }}
            >
              <Icon name="revert" size={14} />
              Reset all settings
            </button>
          ) : null}
        </div>
        <div className="settings-content">
          <ErrorMessage
            error={settings.error ?? (waiting ? harnesses.error : null)}
          />
          {group?.harness ? <HarnessStatus harness={group.harness} /> : null}
          {appearance ? (
            // The browser keeps the theme: the page needs no API data.
            <Appearance />
          ) : group && page ? (
            <ViewContext.Provider value={group.view}>
              <page.Content
                key={`${group.scope}/${page.id}`}
                data={group.view}
              />
            </ViewContext.Provider>
          ) : settings.isPending || (waiting && harnesses.isPending) ? (
            <Loading />
          ) : null}
        </div>
      </div>
      {data && resetAll ? (
        <ResetAllDialog
          data={data}
          onClose={() => {
            setResetAll(false);
          }}
        />
      ) : null}
    </section>
  );
}
