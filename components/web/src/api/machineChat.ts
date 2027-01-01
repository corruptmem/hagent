import { queryOptions } from "@tanstack/react-query";
import { appUrl } from "../base";
import { request, sendForm } from "./client";
import type { ReasoningEffort, ValidationIssue } from "./types";

// The chat of a machine agent (TASK-210.16, docs/api.md "Chat of a machine
// agent"). The agent posts messages, steps and questions; each operator
// message goes into the inbox of the agent. Its own module, so that the
// machine chat does not share a file with other work.

/** The turn of an agent message: the inbox item that started it. */
export interface MachineTurn {
  trace_id: string | null;
  item_id: string | null;
  /** The inbox of the item. Null for a turn with no item. */
  inbox?: string | null;
  cause: string;
  cause_text: string;
  started_at: string | null;
  ended_at: string | null;
  cost_usd: number | null;
  model_calls: number | null;
}

/** A file of a message (design-machine 5.7.8). */
export interface MachineFile {
  id: string;
  name: string;
  size: number;
  content_type: string;
}

/** A control that the agent declared for the composer (5.7.7). */
export type MachineOption =
  | {
      key: string;
      type: "choice";
      label: string;
      default: string;
      /** `hint` is plain machine text (TASK-210.41): show it as text. */
      choices: { value: string; label: string; hint?: string }[];
    }
  | { key: string; type: "toggle"; label: string; default: boolean };

/** A link that the agent put into the header of its page (5.7.9). The label is
 * text of the machine. */
export interface HeaderLink {
  key: string;
  label: string;
  icon: string;
  /** The port of the agent, or null for an outside address. */
  port: string | null;
  path: string | null;
  /** The address to open. Null: the link is off. */
  url: string | null;
  host: string | null;
  state: "active" | "off";
}

/** The values of the options that the operator changed. */
export type OptionValues = Record<string, string | boolean>;

/** The stop of a turn (TASK-293.1). The app can only ask: the agent program ends its
 * own work, and an older one does not know the stop. */
export interface StopState {
  /** The operator asked the agent to stop the turn. */
  stopped?: boolean;
  /** The agent said that the turn is over. */
  stop_confirmed?: boolean;
  /** The answer was there before the stop. */
  answered?: boolean;
}

/** An item of the inbox of the agent. */
export interface MachineInboxItem extends StopState {
  id: string;
  /** The name of its inbox (TASK-266). */
  inbox?: string;
  kind: string;
  cause: string;
  cause_text: string;
  created_at: string;
  state: "queued" | "leased" | "acked" | "expired" | "failed";
  data: { text?: unknown } & Record<string, unknown>;
  ended_at?: string | null;
  /** The operator can remove the item now (TASK-210.26). */
  removable?: boolean;
  /** The operator removed the item before the agent got it. */
  removed?: boolean;
  /** The agent has the item, so the operator can stop its turn (TASK-293.1). */
  stoppable?: boolean;
  /** The operator can send the failed item again now (TASK-293.7). */
  resendable?: boolean;
  /** The failed item that this one repeats. */
  resent_from?: string | null;
  /** The item that repeats this failed one. */
  resent_as?: string | null;
}

/** The waiting items of one inbox. */
export interface InboxCount {
  inbox: string;
  waiting: number;
}

/** A page of the items of all inboxes, newest first. */
export interface MachineInboxPage {
  items: MachineInboxItem[];
  next_cursor: string | null;
  /** Each inbox with waiting items: `default` first (TASK-266.3). An older app
   * does not send it. */
  inboxes?: InboxCount[];
  /** The inboxes that `inboxes` leaves out. */
  more_inboxes?: number;
}

/** A turn of `GET .../machine/turns`, from the records of the app. */
export interface MachineTurnRow extends StopState {
  trace_id: string;
  cause_text: string;
  started_at: string | null;
  ended_at: string | null;
  cost_usd: number | null;
  model_calls: number | null;
  ha_calls: number;
  errors: number;
  text: string | null;
  state?: MachineInboxItem["state"] | null;
  removed?: boolean;
  /** The spans that the agent sent, and those with an error. */
  spans?: number;
  reported_errors?: number;
}

/** The filters of the turn list. The app applies them to all turns. */
export interface TurnFilters {
  type: "" | "message" | "trigger" | "schedule" | "error";
  q: string;
  /** ISO times, or null for no bound. */
  since: string | null;
  until: string | null;
}

/** The app records without a trace in one UTC hour (TASK-252). */
export interface MachineOutsideHour {
  /** The start of the hour, `YYYY-MM-DDTHH:00:00Z`. */
  hour: string;
  model_calls: number;
  cost_usd: number;
  ha_calls: number;
}

export interface MachineTurnPage {
  turns: MachineTurnRow[];
  /** Only on the first page: null on the next pages. */
  outside?: MachineOutsideHour[] | null;
  next_cursor: string | null;
  /** The turns behind this page, or null when the app did not count them. */
  older?: number | null;
  /** The search stopped here for its time limit. `next_cursor` goes on. */
  searched_to?: string | null;
}

export interface MachineChoice {
  id: string;
  label: string;
}

/** What the app did with the notice of a message (design-machine 5.7.5). */
export type NoticeState =
  "none" | "sent" | "no_target" | "limited" | "downgraded";

/** A person that a message names, with the name of that time (TASK-267.5). */
export interface MessagePerson {
  id: string;
  name: string;
}

/** The connected program that sent a message, and the person who connected it
 * (TASK-274). Each name is text that nobody checked. */
export interface ProgramSender {
  program: string;
  user_id: string | null;
  user_name: string | null;
}

/** One receiver of a notice (TASK-267.4). `via`: the paths that took it (Web
 * Push, HA), or with `ok` false the paths that the app tried: none for a named
 * person with no path. */
export interface NoticeReceiver {
  kind: "person" | "service";
  id: string;
  name: string;
  via: ("push" | "ha")[];
  ok: boolean;
}

/** The notice of a chat entry. `notice_to`: null while the send runs, and
 * `unknown` when the app has no record. */
interface EntryNotice {
  notice?: NoticeState;
  notice_to?: NoticeReceiver[] | "unknown" | null;
}

export interface ChatPanel {
  format: number;
  mode: "once" | "repeat";
  revision: number;
  data_revision: number;
  state: "open" | "sent" | "closed";
  a2ui: unknown;
  submission?: {
    user_id: string | null;
    user_name: string | null;
    values: Record<string, number | string[]>;
  };
}

/** The MCP Apps view of a message (TASK-317). The page itself comes live from the
 * machine. */
export interface ChatView {
  port: string;
  tool: string | null;
  uri: string;
  /** In px. The chat keeps this place before the view loads. */
  height: number;
  /** The name of the agent. */
  sender: string;
}

export interface PanelAction {
  name: string;
  surfaceId: string;
  sourceComponentId: string;
  context: Record<string, unknown>;
}

/** A message of the agent, of the operator or of a connected program. The agent
 * text is model text. */
export interface MachineMessageEntry extends EntryNotice, StopState {
  type: "message";
  cursor: string;
  id: string;
  role: "agent" | "operator" | "program";
  /** Only with the role `program`. */
  program?: ProgramSender;
  kind: string;
  text: string;
  created_at: string;
  panel?: ChatPanel;
  panel_sender?: string;
  panel_enabled?: boolean;
  view?: ChatView;
  /** Agent messages. */
  state?: "draft" | "final" | "cut";
  /** True for a remark: a text before more work of the same turn (design-machine
   * 5.7.2). An older agent never sets it. */
  interim?: boolean;
  /** The revision of the text of a draft. 0: the app has none in memory. */
  live?: number;
  /** The inbox item that the message answers. */
  in_reply_to?: string | null;
  /** The only people who get the notice. Null: the message is for everyone. */
  to?: MessagePerson[] | null;
  title?: string | null;
  choices?: MachineChoice[] | null;
  question?: {
    state: "open" | "answered" | "expired" | "withdrawn";
    /** `choice` is the ID of the chosen choice (design-machine 5.7.1):
     * look up its label in `choices`. */
    answer: {
      choice?: string;
      text?: string | null;
      user_id?: string | null;
      /** The name of the person, as it was at that time (TASK-267.2). */
      user_name?: string | null;
      at?: string;
    } | null;
  } | null;
  pin?: { id: string; open: boolean } | null;
  /** How the app notified the operator. */
  notify?: "normal" | "critical" | null;
  /** The time at which an open question ends. */
  expires_at?: string | null;
  attachments?: MachineFile[];
  turn?: MachineTurn;
  /** Operator messages. The person who wrote it, as the login names them
   * (TASK-267.2). Null with no login and on an old message. */
  user_id?: string | null;
  user_name?: string | null;
  chips?: { key: string; label: string; value_label: string }[];
  failed?: boolean;
  /** The operator removed the message from the inbox (TASK-210.26). */
  removed?: boolean;
  /** The operator can send the failed message again now (TASK-293.7). */
  resendable?: boolean;
  /** The inbox of the item: `default`, or the one of the question that the
   * message answers (TASK-266.2). */
  inbox?: string;
  /** The state of the inbox item of the message. */
  item_state?: MachineInboxItem["state"] | null;
}

export interface MachineStepEntry {
  type: "step";
  cursor: string;
  id: string;
  text: string;
  at: string;
  /** The trace context of the post, or null. */
  trace?: { trace_id: string; span_id: string | null } | null;
  turn: MachineTurn;
}

export interface MachineDividerEntry {
  type: "divider";
  cause: string;
  cause_text: string;
  at: string;
  item_id: string;
}

/** The entities and the domains of a part of an access. */
export interface AccessTargets {
  entities: string[];
  domains: string[];
}

/** The services of a harness request (TASK-248.2): `allow` names exact
 * services, and `any` asks for each service that is not indirect. */
export interface RequestServices {
  any: boolean;
  allow: string[];
}

/** The HA access of a harness request (design-machine section 5.10). It
 * maps directly onto `tools.ha` (TASK-248.2): no level. A stored request
 * from before TASK-248.2 can still have `level` and a list of services;
 * the card reads both forms (`RequestCard.tsx`). */
export interface HaAccess {
  read: AccessTargets;
  control: AccessTargets;
  services: RequestServices | string[];
  /** Only in a stored request from before TASK-248.2. */
  level?: string | null;
}

/** What an approval changes in the definition now. */
export interface RequestGrant {
  base_version: number;
  /** The app text of the card: one line for each change, for example
   * "Control: 4 entities" and "Services: input_number.set_value". An app
   * before TASK-248.2 sends none: the card then shows only the parts. */
  changes?: string[];
  /** Only for `limits`: the limits of the machine that the grant starts from. */
  base_limits?: LimitsAccess;
}

/** The grant of a request for HA access (TASK-248.2). */
export interface HaGrant extends RequestGrant {
  /** Goes into `tools.ha.read`. */
  read_add: AccessTargets;
  /** Goes into `tools.ha.control`. */
  control_add: AccessTargets;
  /** Goes into `tools.ha.services.allow`. */
  services_add: string[];
  /** `tools.ha.services.any` before and after. */
  services_any: { from: boolean; to: boolean };
}

/** The grant of a request for hosts or for the radio data (TASK-260): `add`
 * names the hosts that go into `machine.egress`, or `radio`, `notes` or
 * `config_files`. For the
 * rights on automations it names `view`, `run`, `run:<entity ID>` and `propose`. */
export interface PartGrant extends RequestGrant {
  add: string[];
}

/** Why the app cannot approve now. */
export interface GrantProblem {
  code: string;
  message: string;
  /** The issues of a `definition_invalid` problem (TASK-278). */
  details?: ValidationIssue[] | undefined;
}

/** The answer of a dry run: the grant, or why there is none. */
export interface GrantPreview {
  grant: RequestGrant | null;
  grant_problem: GrantProblem | null;
}

/** The rights on the automations of a request (TASK-290): only the fields that
 * the request asks for. `run` is `true` for each automation, or a list. */
export interface AutomationAccess {
  view?: boolean;
  run?: boolean | string[];
  propose?: boolean;
}

/** What a request asks for, and what a decision granted: the HA access, the
 * hosts (`api.example.com:443`), `true` for the radio data or the notes, or
 * the rights on the automations. */
export type RequestAccess = HaAccess | string[] | boolean | AutomationAccess;

/** A limit of a machine that a request can raise (TASK-301). */
export type LimitField = "memory_mib" | "disk_gib" | "cpus" | "processes";

/** The new limits of a request, as totals. */
export type LimitsAccess = Partial<Record<LimitField, number>>;

/** One limit on the card. The numbers come from the host. `null`: not known. */
export interface LimitRow {
  field: LimitField;
  now: number | null;
  wanted: number;
  used: number | null;
  peak: number | null;
  /** The most that the machine settings permit. */
  setting: number;
  host_total: number | null;
  host_free: number | null;
  /** The limits of all machines together after the approval. */
  all_limits: number | null;
}

interface RequestOf<
  Access extends RequestAccess | LimitsAccess | null,
  Grant extends RequestGrant,
> {
  id: string;
  state:
    | "open"
    | "approved"
    | "partially_approved"
    | "denied"
    | "expired"
    | "withdrawn"
    | "revoked";
  /** Text of the app: it names the permission. */
  title: string;
  /** Text of the agent. Show it with `AgentReason`, never as a title. */
  reason: string;
  message_id: string;
  created_at: string;
  expires_at: string;
  decision: {
    by: string;
    user_id?: string | null;
    user_name?: string | null;
    at: string;
    note: string | null;
    version: number | null;
    /** Null for a denied or expired request. */
    granted: Access | null;
    not_granted: Access | null;
    /** The end of the hosts, when the operator gave one (TASK-293.16). */
    ends_at?: string;
    /** The changes of approved limits, as text (TASK-301). */
    changes?: string[];
  } | null;
  /** The undos of the decisions on the request, oldest first (TASK-210.42). */
  undos: RequestUndo[];
  entities: { entity_id: string; name: string | null; known: boolean | null }[];
  grant: Grant | null;
  /** Why the app cannot approve the whole request now. */
  grant_problem: GrantProblem | null;
}

/** A request for more HA access (TASK-210.17). */
export interface HaScopeRequest extends RequestOf<HaAccess, HaGrant> {
  kind: "ha_scope";
  ha: HaAccess;
}

/** A request for hosts of the egress allowlist (TASK-260). */
export interface EgressRequest extends RequestOf<string[], PartGrant> {
  kind: "egress";
  egress: string[];
}

/** A request for the radio data (TASK-260). */
export interface RadioRequest extends RequestOf<boolean, PartGrant> {
  kind: "radio";
  radio: boolean;
}

/** A request for the right to change notes (TASK-291). */
export interface NotesRequest extends RequestOf<boolean, PartGrant> {
  kind: "notes";
  notes: boolean;
}

/** A request for the right to the config files of HA (TASK-300). */
export interface ConfigFilesRequest extends RequestOf<boolean, PartGrant> {
  kind: "config_files";
  config_files: boolean;
}

/** A request for rights on the automations of HA (TASK-290). */
export interface AutomationsRequest extends RequestOf<
  AutomationAccess,
  PartGrant
> {
  kind: "automations";
  automations: AutomationAccess;
}

/** A request for a permission. */
export type AccessRequest =
  | HaScopeRequest
  | EgressRequest
  | RadioRequest
  | NotesRequest
  | ConfigFilesRequest
  | AutomationsRequest;

/** The facts of a new or changed automation. The content is not here: the card
 * reads it on its own (`AutomationContent`). */
export interface AutomationChange {
  action: "add" | "edit";
  automation_id: string;
  entity_id: string | null;
  /** The name in the new content. A hidden character shows as its number. */
  name: string;
  /** The entity that has the ID in HA now. Null when there is none. */
  target: string | null;
  /** True when the agent could not send this change now. The approval of the
   * operator still works. */
  right_off: boolean;
  /** The digest of the content that the agent changed. Null for a new one. */
  base: string | null;
  /** The digest of the new content. An approval names it. */
  digest: string;
  /** True for a change with no question (the right `change`). */
  direct: boolean;
  /** True while the app does not know if HA did the write or the undo. */
  writing: boolean;
  /** The ID of this write or undo while it waits for HA, else null. */
  operation: string | null;
  /** True while it is an undo. */
  undoing: boolean;
}

/** A new or changed automation (TASK-290). It changes no definition, so the
 * grant is null. */
export interface AutomationChangeRequest extends RequestOf<null, never> {
  kind: "automation_change";
  change: AutomationChange;
}

/** A request for a larger machine (TASK-301). */
export interface LimitsRequest extends RequestOf<LimitsAccess, RequestGrant> {
  kind: "limits";
  limits: LimitsAccess;
  /** Only for an open request. `null`: the app cannot read the machine now. */
  machine?: {
    limits: LimitRow[];
    /** The memory kills since the start of the machine. */
    memory_kills: number | null;
    memory_kills_day: number;
    last_kill_at: string | null;
  } | null;
}

/** One file of a change of config files. */
export interface ChangedFile {
  path: string;
  action: "add" | "edit" | "delete";
  /** The digests of the content before and after. Null is no file. */
  base: string | null;
  digest: string | null;
  /** True for a file that HA writes itself, for example `scripts.yaml`. */
  ha_writes: boolean;
}

/** The facts of a change of config files (TASK-300). The content is not here:
 * the card reads it on its own (`FileContent`). */
export interface FileChange {
  files: ChangedFile[];
  /** An approval names it. It stands for each path with its old and new content. */
  digest: string;
  /** The reload actions that make the change active, for example
   * `input_boolean.reload`. */
  reload: string[];
  /** The integrations that need a restart of HA. */
  restart: string[];
  /** The files that the configuration does not use. */
  unused: string[];
  /** The integrations that the check left out. Before the write: HA does not run
   * them yet, or their package is not there. After the write: only the package. */
  unchecked: string[];
  /** Why an undo of the change cannot work, or null. The digest covers it. */
  no_undo: string | null;
  /** Null before the write. False while a reload or a restart is necessary. */
  active: boolean | null;
  /** Why the last approval or undo wrote nothing. */
  problem: {
    code: string;
    message: string;
    at: string;
    undo: boolean;
  } | null;
  /** As in `AutomationChange`. */
  writing: boolean;
  operation: string | null;
  undoing: boolean;
  right_off: boolean;
  /** Why no write can work now, for example the option of HA that is off. */
  link_problem: string | null;
}

/** A change of config files (TASK-300). It changes no definition. */
export interface FileChangeRequest extends RequestOf<null, never> {
  kind: "file_change";
  change: FileChange;
}

/** `secret`: the line looks like a secret. `uses_secret`: it uses a value of
 * `secrets.yaml`. `runs`: it can start programs or send data out. */
export type LineWarning = "secret" | "uses_secret" | "runs";

export interface FileLine {
  mark: " " | "-" | "+" | "@";
  text: string;
  warnings: LineWarning[];
}

/** What the operator sees of a change of config files. */
export interface FileContent {
  digest: string;
  /** `path` is the one of `ChangedFile`. `name` shows each hidden character. */
  files: { path: string; name: string; diff: FileLine[] }[];
}

/** A request whose approval writes something into HA. */
export type ChangeRequest = AutomationChangeRequest | FileChangeRequest;

/** A harness request: the agent asks for a permission, for a larger machine, or to
 * write an automation or config files. */
export type HarnessRequest = AccessRequest | ChangeRequest | LimitsRequest;

/** What the operator sees of a new or changed automation. */
export interface AutomationContent {
  digest: string;
  name: string;
  /** The YAML. `@` stands for lines that are the same. */
  diff: { mark: " " | "-" | "+" | "@"; text: string }[];
  /** What the new content names. */
  names: {
    entities: string[];
    services: string[];
    devices: string[];
    areas: string[];
    floors: string[];
    labels: string[];
    blueprint: string | null;
    /** A template can name more. */
    templates: boolean;
  };
}

/** One undo of a decision (TASK-210.42). `version` is the definition
 * version that took the grant back, or null when it changed nothing. */
export interface RequestUndo {
  by: string;
  user_id?: string | null;
  user_name?: string | null;
  at: string;
  decision: "approved" | "partially_approved" | "denied";
  version: number | null;
  /** The parts that the undo took back, as text. */
  taken_back: string[];
  /** The parts that the undo kept, with the reason. */
  kept: { part: string; reason: string }[];
}

export type MachineRequestEntry = HarnessRequest &
  EntryNotice & {
    type: "request";
    cursor: string;
    turn: MachineTurn;
  };

export interface RequestApproval {
  note?: string;
  subset?: RequestAccess | LimitsAccess;
  /** The version of the grant that the operator saw. */
  base_version: number;
  /** Only for `limits`: the value of the grant that the operator saw. */
  base_limits?: LimitsAccess;
  /** The time that the hosts of an `egress` request stay open (TASK-293.16).
   * Without it, they stay open. */
  duration?: "1h" | "1d" | "always";
}

export type MachineEntry =
  | MachineMessageEntry
  | MachineStepEntry
  | MachineDividerEntry
  | MachineRequestEntry;

export interface MachineChatPage {
  agent_id: string;
  entries: MachineEntry[];
  next_cursor: string | null;
  /** Only on the newest page: the position that a person read who saw it
   * (TASK-267.3). */
  read_to?: number;
}

/** A cause that stops the work of the agent (TASK-210.33, TASK-210.36,
 * TASK-210.38). */
export interface MachineProblem {
  code: string;
  message: string;
  /** The time of the last refused call, or of the last read of the inbox. For
   * `inbox_behind`, the items wait since then. */
  since: string | null;
  /** The time at which the problem ends with no action. */
  until: string | null;
  /** The inbox of `inbox_not_read`, `inbox_behind` (TASK-266.3) and
   * `agent_not_started`. */
  inbox?: string | null;
  /** The last lines of the log of the agent, for `agent_not_started`
   * (TASK-293.19). */
  log?: string[];
}

/** What the agent does with the items of the inbox `default` that it has
 * (TASK-307). `lost`: each lease ended, so the agent does not respond. */
export type MachineHold = "working" | "budget" | "model" | "lost";

export interface MachineProblems {
  problems: MachineProblem[];
  /** The items of the inbox `default` that the agent did not end. */
  waiting: number;
  /** Null when the agent has no item. */
  hold?: MachineHold | null;
  /** The last read of the inbox `default` since the start of the app. */
  last_read: string | null;
}

const base = (id: string) => `api/agents/${encodeURIComponent(id)}`;

/** Entries of the newest page. */
export const PAGE = 100;

interface ModelAccess {
  model_problem: string | null;
  allowed_models: {
    key: string;
    callable: boolean;
    problem: string | null;
    /** `budget_spent` passes with no action. */
    problem_code: "model_not_callable" | "budget_spent" | null;
    effort_cap: ReasoningEffort | null;
  }[];
}

export const machineChatApi = {
  models: (agentId: string) =>
    request<ModelAccess>("GET", `${base(agentId)}/machine/models`),
  page: (agentId: string, before?: string) =>
    request<MachineChatPage>(
      "GET",
      `${base(agentId)}/machine/chat?limit=${String(PAGE)}${
        before ? `&before=${encodeURIComponent(before)}` : ""
      }`,
    ),
  /** `more` holds only the values that the operator set, and the ID of the
   * message: the app takes one ID once. */
  send: (
    agentId: string,
    text: string,
    more: {
      options?: OptionValues;
      attachments?: string[];
      client_id?: string;
    } = {},
  ) =>
    request<{ invocation_id: string; item_id: string | null }>(
      "POST",
      `${base(agentId)}/chat/messages`,
      { text, ...more },
    ),
  options: async (agentId: string) =>
    (
      await request<{ options: MachineOption[] }>(
        "GET",
        `${base(agentId)}/machine/options`,
      )
    ).options,
  upload: (agentId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return sendForm<MachineFile>(`${base(agentId)}/machine/files`, form);
  },
  fileUrl: (agentId: string, fileId: string) =>
    appUrl(
      `${base(agentId)}/machine/files/${encodeURIComponent(fileId)}`,
    ).toString(),
  inbox: (
    agentId: string,
    state: "waiting" | "ended",
    limit: number,
    before?: string,
    signal?: AbortSignal,
  ) =>
    request<MachineInboxPage>(
      "GET",
      `${base(agentId)}/machine/inbox?state=${state}&limit=${String(limit)}${
        before ? `&before=${encodeURIComponent(before)}` : ""
      }`,
      undefined,
      signal,
    ),
  /** Remove a waiting item: the agent never gets it. */
  removeItem: (agentId: string, itemId: string) =>
    request<MachineInboxItem>(
      "POST",
      `${base(agentId)}/machine/inbox/${encodeURIComponent(itemId)}/remove`,
    ),
  /** Stop the turn of an item that the agent has. */
  stopItem: (agentId: string, itemId: string) =>
    request<MachineInboxItem>(
      "POST",
      `${base(agentId)}/machine/inbox/${encodeURIComponent(itemId)}/stop`,
    ),
  /** Send a failed item again. The answer is the new item. */
  resendItem: (agentId: string, itemId: string) =>
    request<MachineInboxItem>(
      "POST",
      `${base(agentId)}/machine/inbox/${encodeURIComponent(itemId)}/resend`,
    ),
  turns: (
    agentId: string,
    filters: TurnFilters,
    limit: number,
    before?: string,
    signal?: AbortSignal,
  ) => {
    const query = new URLSearchParams({ limit: String(limit) });
    for (const [key, value] of Object.entries({ ...filters, before }))
      if (value) query.set(key, value);
    return request<MachineTurnPage>(
      "GET",
      `${base(agentId)}/machine/turns?${query.toString()}`,
      undefined,
      signal,
    );
  },
  turn: (agentId: string, traceId: string, signal?: AbortSignal) =>
    request<MachineTurnRow>(
      "GET",
      `${base(agentId)}/machine/turns/${encodeURIComponent(traceId)}`,
      undefined,
      signal,
    ),
  panelAction: (
    agentId: string,
    messageId: string,
    body: {
      action: PanelAction;
      key: string;
      revision: number;
      data_revision: number;
    },
  ) =>
    request<{ item_id: string }>(
      "POST",
      base(agentId) +
        "/machine/messages/" +
        encodeURIComponent(messageId) +
        "/panel-action",
      body,
    ),
  answer: (agentId: string, messageId: string, choice: string) =>
    request<MachineMessageEntry>(
      "POST",
      `${base(agentId)}/machine/messages/${encodeURIComponent(messageId)}/answer`,
      { choice },
    ),
  problems: (agentId: string) =>
    request<MachineProblems>("GET", `${base(agentId)}/machine/problems`),
  openRequests: async (agentId: string) =>
    (
      await request<{ requests: HarnessRequest[] }>(
        "GET",
        `${base(agentId)}/machine/requests?state=open`,
      )
    ).requests,
  /** The grant of an approval now. It saves nothing. */
  previewGrant: (
    agentId: string,
    requestId: string,
    subset: RequestAccess | LimitsAccess,
  ) =>
    request<GrantPreview>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/approve`,
      { subset, dry_run: true },
    ),
  approve: (agentId: string, requestId: string, body: RequestApproval) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/approve`,
      body,
    ),
  /** The content of a new or changed automation (TASK-290). */
  automationContent: (agentId: string, requestId: string) =>
    request<AutomationContent>(
      "GET",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/content`,
    ),
  /** The content of a change of config files (TASK-300). */
  fileContent: (agentId: string, requestId: string) =>
    request<FileContent>(
      "GET",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/content`,
    ),
  /** Make a written change of config files active. A restart of HA needs its own
   * confirmation. */
  activate: (
    agentId: string,
    requestId: string,
    body: { action: "reload" } | { action: "restart"; confirm: true },
  ) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/activate`,
      body,
    ),
  /** Write the change. `digest` names the content that the operator saw:
   * the app writes this content or nothing. */
  approveChange: (
    agentId: string,
    requestId: string,
    body: { digest: string; note?: string },
  ) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/approve`,
      body,
    ),
  deny: (agentId: string, requestId: string, body: { note?: string }) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/deny`,
      body,
    ),
  /** Undo the decision on a request (TASK-210.42). `decidedAt` is the
   * `decision.at` that the operator saw. Each decision has a new `at`, so
   * the app refuses the undo with `conflict` when the decision changed
   * since. */
  undo: (
    agentId: string,
    requestId: string,
    decidedAt: string,
    /** Only for an automation: the entity that the card shows for the undo. */
    target?: { entity_id: string | null },
  ) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/undo`,
      { decided_at: decidedAt, ...target },
    ),
  /** End the wait for the answer of HA about a change. `operation` is the
   * one that the card shows. The app refuses another one. */
  release: (agentId: string, requestId: string, operation: string) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/release`,
      { operation },
    ),
};

/** `GET api/machine/pool` (TASK-210.32). */
export interface MachinePool {
  /** False while the machine harness does not run. */
  available: boolean;
  problems: { code: string; message: string }[];
}

export const getMachinePool = () =>
  request<MachinePool>("GET", "api/machine/pool");

/** One machine that no agent has (TASK-292.8). */
export interface UnknownMachine {
  name: string;
  reason: "no_agent" | "other_installation" | "other_name" | "delete_failed";
  /** The live agent with the ID of the machine, or null. */
  agent: string | null;
  state: "running" | "stopped";
  created_at: string | null;
  versions: number;
  deletable: boolean;
  adoptable: boolean;
  /** The error of the delete, for `delete_failed`. */
  error: string | null;
}

export const getUnknownMachines = () =>
  request<{ available: boolean; machines: UnknownMachine[] }>(
    "GET",
    "api/machine/unknown",
  );

export const deleteMachine = (name: string) =>
  request<{ deleted: boolean }>(
    "DELETE",
    `api/machine/unknown/${encodeURIComponent(name)}`,
  );

/** `agentName` names the new agent. Leave it out when an agent of the database
 * has the machine. */
export const adoptMachine = (name: string, agentName?: string) =>
  request<{ agent_id: string; name: string }>(
    "POST",
    `api/machine/unknown/${encodeURIComponent(name)}/adopt`,
    agentName === undefined ? {} : { name: agentName },
  );

export const machineChatKeys = {
  models: (agentId: string) => ["machine-chat", agentId, "models"] as const,
  pool: ["machine-pool"] as const,
  unknown: ["machine-unknown"] as const,
  all: ["machine-chat"] as const,
  agent: (agentId: string) => ["machine-chat", agentId] as const,
  /** Below the key of the agent: a `machine_chat` event reloads them. */
  requests: (agentId: string) => ["machine-chat", agentId, "requests"] as const,
  problems: (agentId: string) => ["machine-chat", agentId, "problems"] as const,
  options: (agentId: string) => ["machine-chat", agentId, "options"] as const,
  headerLinks: (agentId: string) =>
    ["machine-chat", agentId, "header-links"] as const,
  inbox: (agentId: string, state: "waiting" | "ended") =>
    ["machine-chat", agentId, "inbox", state] as const,
  turns: (agentId: string, filters: TurnFilters) =>
    ["machine-chat", agentId, "turns", filters] as const,
  turn: (agentId: string, traceId: string) =>
    ["machine-chat", agentId, "turn", traceId] as const,
  files: (agentId: string, requestId: string) =>
    ["machine-chat", agentId, "files", requestId] as const,
  automation: (agentId: string, requestId: string) =>
    ["machine-chat", agentId, "automation", requestId] as const,
  grant: (agentId: string, requestId: string, subset: string) =>
    ["machine-chat", agentId, "grant", requestId, subset] as const,
};

export const headerLinksQuery = (agentId: string) =>
  queryOptions({
    queryKey: machineChatKeys.headerLinks(agentId),
    queryFn: async ({ signal }) =>
      (
        await request<{ links: HeaderLink[] }>(
          "GET",
          `${base(agentId)}/machine/header-links`,
          undefined,
          signal,
        )
      ).links,
  });
