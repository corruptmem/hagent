import { NEW_AGENT_TEXT } from "../help";

/**
 * The guide "What makes a good brief" beside the form of a new agent
 * (TASK-231.3): five numbered points. A harness whose agent takes a brief
 * passes it to `NewAgentForm` as `aside`.
 */
export function BriefGuide() {
  return (
    <aside className="brief-guide" aria-labelledby="brief-guide-title">
      <h2 id="brief-guide-title">{NEW_AGENT_TEXT.guideTitle}</h2>
      <ol>
        {NEW_AGENT_TEXT.guide.map((point, i) => (
          <li key={point.title}>
            <span className="brief-guide-number" aria-hidden="true">
              {i + 1}
            </span>
            <div>
              <h3>{point.title}</h3>
              <p>{point.text}</p>
            </div>
          </li>
        ))}
      </ol>
    </aside>
  );
}
