import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import {
  pushApi,
  pushKeys,
  pushQuery,
  type PushState,
  type TestResult,
} from "../../../api/push";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Icon, Loading } from "../../../components/ui";
import { PUSH } from "../../../help";
import {
  deviceOf,
  readBrowser,
  subscribe,
  unsubscribe,
  type BrowserPush,
} from "../../../push";
import { SettingCard } from "../parts";

const RESULT: Record<TestResult, string> = PUSH.results;

/**
 * General > Notifications: the notices on this phone or browser (TASK-267.4),
 * and the other devices of the person.
 */
export function DeviceNotices() {
  const push = useQuery(pushQuery());
  const key = push.data?.public_key ?? null;
  const browser = useQuery({
    queryKey: [...pushKeys.state, "browser", key],
    queryFn: () => readBrowser(key ?? ""),
    enabled: key !== null,
  });
  return (
    <SettingCard title={PUSH.title} help={PUSH.help}>
      <ErrorMessage error={push.error ?? browser.error} />
      {push.data && key === null ? (
        <p>{PUSH.loginOff}</p>
      ) : push.data && key !== null && browser.data ? (
        <Devices push={push.data} publicKey={key} browser={browser.data} />
      ) : push.isPending || browser.isLoading ? (
        <Loading />
      ) : null}
    </SettingCard>
  );
}

function Devices({
  push,
  publicKey,
  browser,
}: {
  push: PushState;
  publicKey: string;
  browser: BrowserPush;
}) {
  const client = useQueryClient();
  const [blocked, setBlocked] = useState(false);
  const own = deviceOf(browser, push.devices);
  const others = push.devices.filter((d) => d !== own);
  const settled = () => client.invalidateQueries({ queryKey: pushKeys.state });
  const turnOn = useMutation({
    mutationFn: async (asked: Promise<PushSubscription>) => {
      const subscription = await asked;
      try {
        await pushApi.turnOn(subscription.toJSON());
      } catch (error) {
        await unsubscribe();
        throw error;
      }
    },
    onError: (error) => {
      if (error.name === "NotAllowedError") setBlocked(true);
    },
    onSettled: settled,
  });
  const turnOff = useMutation({
    mutationFn: async (id: string) => {
      await pushApi.turnOff(id);
      if (id === own?.id) await unsubscribe();
    },
    onSettled: settled,
  });
  const test = useMutation({ mutationFn: pushApi.test, onSettled: settled });
  const busy = turnOn.isPending || turnOff.isPending || test.isPending;
  const failed = blocked ? null : turnOn.error;

  let state: ReactNode;
  if (own)
    state = (
      <>
        <span className="account-name">{PUSH.on}</span>
        <span className="push-actions">
          <button
            type="button"
            disabled={busy}
            aria-busy={test.isPending}
            onClick={() => {
              test.mutate(own.id);
            }}
          >
            Send a test
          </button>
          <button
            type="button"
            disabled={busy}
            aria-busy={turnOff.isPending}
            onClick={() => {
              test.reset();
              turnOff.mutate(own.id);
            }}
          >
            Turn off
          </button>
        </span>
      </>
    );
  else if (browser.state !== "ready" || blocked)
    state = (
      <span>{PUSH[browser.state === "ready" ? "blocked" : browser.state]}</span>
    );
  else
    state = (
      <>
        <span className="account-name">{PUSH.off}</span>
        <button
          type="button"
          className="primary"
          disabled={busy}
          aria-busy={turnOn.isPending}
          onClick={() => {
            // Safari permits this call only directly in the tap.
            turnOn.mutate(subscribe(browser.registration, publicKey));
          }}
        >
          Turn on
        </button>
      </>
    );
  return (
    <>
      <div className="account-row">{state}</div>
      {test.data ? (
        <p
          role="status"
          className={
            test.data.result === "sent" ? "target-empty" : "warning-box"
          }
        >
          {RESULT[test.data.result]}
        </p>
      ) : null}
      <ErrorMessage error={failed ?? turnOff.error ?? test.error} />
      {others.length ? (
        <div className="field setting-field">
          <span className="setting-label" id="push-others">
            {PUSH.others}
          </span>
          <ul className="target-list" aria-labelledby="push-others">
            {others.map((device) => (
              <li key={device.id}>
                <span className="target-text">
                  <span className="target-name">{device.name}</span>
                  <span className="target-detail">
                    Since {formatDate(device.created_at)}
                  </span>
                </span>
                <button
                  type="button"
                  className="icon-button"
                  aria-label={`Turn off ${device.name}`}
                  title="Turn off"
                  disabled={busy}
                  onClick={() => {
                    turnOff.mutate(device.id);
                  }}
                >
                  <Icon name="trash" size={15} />
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </>
  );
}
