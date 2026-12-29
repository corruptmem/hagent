import { Link } from "@tanstack/react-router";
import { useId, useRef, useState, type MouseEvent } from "react";
import { BuildLine } from "../../components/BuildLine";
import { Icon } from "../../components/ui";
import {
  formatMs,
  HEALTH_TONE,
  HEALTH_WORD,
  POPOVER_PULSES,
  summarize,
  usePulse,
} from "../../pulse";
import { PulseChart } from "./PulseChart";

/**
 * The status pill of the top bar (TASK-231.1): Healthy, Slow or Stalled
 * and the current pause, each second. Hover or focus opens a popover with
 * the last 40 s. On a phone, the first tap opens the popover, and the
 * second tap opens the System health page.
 */
export function StatusPill() {
  const { pulse, now } = usePulse();
  const summary = summarize(pulse, now, POPOVER_PULSES);
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  // A tap sends pointerdown, then mouseenter and focus (which open the
  // popover), then click. So the state at pointerdown decides the tap:
  // closed opens the popover, open follows the link.
  const tapStart = useRef<boolean | null>(null);
  const popoverId = useId();
  const word = HEALTH_WORD[summary.health];
  const tone = HEALTH_TONE[summary.health];
  const live = pulse.connection === "open";
  const onClick = (event: MouseEvent) => {
    if (tapStart.current === false) {
      event.preventDefault();
      setOpen(true);
    } else {
      // The click goes to the page (a second tap, a mouse click or Enter).
      // The top bar stays, and a touch or a key gives no mouseleave or
      // blur: so close the popover here.
      setOpen(false);
    }
    tapStart.current = null;
  };
  return (
    <div
      ref={root}
      className="status-pill-wrap"
      onMouseEnter={() => {
        setOpen(true);
      }}
      onMouseLeave={() => {
        setOpen(false);
      }}
      onFocus={() => {
        setOpen(true);
      }}
      onBlur={(event) => {
        if (!root.current?.contains(event.relatedTarget)) setOpen(false);
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape") setOpen(false);
      }}
    >
      <Link
        to="/health"
        className={`status-pill ${tone}`}
        aria-label={`System health: ${word}${live && summary.nowMs != null ? `, ${formatMs(summary.nowMs)}` : ""}`}
        aria-describedby={open ? popoverId : undefined}
        onPointerDown={(event) => {
          tapStart.current = event.pointerType === "touch" ? open : null;
        }}
        onClick={onClick}
      >
        <span className="status-pill-dot" aria-hidden="true" />
        <span className="status-pill-word">{word}</span>
        {live && summary.nowMs != null ? (
          <span className="status-pill-ms num">{formatMs(summary.nowMs)}</span>
        ) : null}
      </Link>
      {open ? (
        <div
          className="status-pill-popover"
          role="group"
          aria-label="Responsiveness"
          id={popoverId}
        >
          <div className="status-pill-head">
            <span>Responsiveness</span>
            <span className={`live-mark${live ? " on" : ""}`}>
              {live ? "Live" : HEALTH_WORD[summary.health]}
            </span>
          </div>
          <PulseChart
            values={summary.window}
            stallMs={pulse.stallMs}
            height={44}
            slots={POPOVER_PULSES}
          />
          <div className="pulse-axis" aria-hidden="true">
            <span>40 s ago</span>
            <span>now</span>
          </div>
          <dl className="pulse-tiles small">
            <div>
              <dt>Now</dt>
              <dd className="num">{formatMs(summary.nowMs)}</dd>
            </div>
            <div>
              <dt>Average</dt>
              <dd className="num">{formatMs(summary.averageMs)}</dd>
            </div>
            <div>
              <dt>Slowest, 40 s</dt>
              <dd className="num">{formatMs(summary.slowestMs)}</dd>
            </div>
          </dl>
          <Link
            to="/health"
            className="status-pill-link"
            onClick={() => {
              setOpen(false);
            }}
          >
            <span>
              <Icon name="inspect" size={14} /> System health
            </span>
            <Icon name="chevron" size={12} />
          </Link>
          <BuildLine />
        </div>
      ) : null}
    </div>
  );
}
