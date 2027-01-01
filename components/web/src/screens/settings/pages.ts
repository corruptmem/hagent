/**
 * The pages of the settings (TASK-231.4). The sidebar shows them in this
 * order, and each has the stable URL `/settings/<scope>/<id>`. The page
 * lists name no agent type: an agent type shows a page when it has a
 * setting of it.
 */
import type { ComponentType } from "react";
import type { ScopedSettings, SettingName } from "../../api/types";
import { BudgetPage, RetentionPage } from "./agentTypes/Limits";
import { ModelsPage } from "./agentTypes/Models";
import { NetworkPage } from "./agentTypes/Network";
import { NewMachinesPage } from "./agentTypes/NewMachines";
import { SkillsPage } from "./agentTypes/Skills";
import { Account } from "./general/Account";
import { Appearance } from "./general/Appearance";
import { GitHub } from "./general/GitHub";
import { History } from "./general/History";
import { Maintenance } from "./general/Maintenance";
import { Notifications } from "./general/Notifications";
import { Programs } from "./general/Programs";
import { Pricing } from "./general/Pricing";
import { Providers } from "./general/Providers";
import { System } from "./general/System";
import { hasAny } from "./model";
import { GENERAL } from "./scopes";

export interface SettingsPage {
  /** The last part of the URL. */
  id: string;
  title: string;
  Content: ComponentType<{ data: ScopedSettings }>;
}

/** The first page. It needs no API data: the browser keeps the theme. */
export const FIRST_PAGE = "appearance";

export const GENERAL_PAGES: readonly SettingsPage[] = [
  { id: FIRST_PAGE, title: "Appearance", Content: Appearance },
  { id: "providers", title: "Providers", Content: Providers },
  { id: "github", title: "GitHub", Content: GitHub },
  { id: "programs", title: "Connected programs", Content: Programs },
  { id: "pricing", title: "Pricing", Content: Pricing },
  { id: "notifications", title: "Notifications", Content: Notifications },
  { id: "system", title: "System", Content: System },
  { id: "maintenance", title: "Maintenance", Content: Maintenance },
  { id: "history", title: "History", Content: History },
  { id: "account", title: "Account", Content: Account },
];

interface AgentTypePage extends SettingsPage {
  /** The page shows when the agent type has one of these settings. */
  settings: readonly SettingName[];
}

const AGENT_TYPE_PAGES: readonly AgentTypePage[] = [
  {
    id: "budget",
    title: "Budget",
    Content: BudgetPage,
    settings: ["daily_budget_usd", "agent_daily_budget_usd"],
  },
  {
    id: "models",
    title: "Models",
    Content: ModelsPage,
    settings: ["allowed_models"],
  },
  {
    id: "skills",
    title: "Skills",
    Content: SkillsPage,
    settings: ["library_skills_default"],
  },
  {
    id: "retention",
    title: "Retention",
    Content: RetentionPage,
    settings: ["record_retention", "trace_limits"],
  },
  // TASK-264.2: the image of a new machine agent.
  {
    id: "image",
    title: "Image",
    Content: NewMachinesPage,
    settings: ["default_image"],
  },
  // TASK-210.40 and TASK-321: the refused networks and the standard hosts of the
  // egress proxy.
  {
    id: "network",
    title: "Network",
    Content: NetworkPage,
    settings: ["egress_standard_hosts", "egress_refused_networks"],
  },
];

/** The pages of one scope, in the order of the sidebar. */
export function pagesOf(view: ScopedSettings): readonly SettingsPage[] {
  if (view.scope.scope === GENERAL) return GENERAL_PAGES;
  return AGENT_TYPE_PAGES.filter((page) => hasAny(view, page.settings));
}
