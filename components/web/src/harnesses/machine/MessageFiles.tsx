/**
 * The files of a message (TASK-315). A picture shows in a box of a fixed size, so
 * the chat does not move when it loads. A press opens it large. Each other file is a
 * download. The app reads the type of a picture from its content, and an `img` element
 * runs no code.
 */
import { useRef, useState } from "react";
import { createPortal } from "react-dom";
import { machineChatApi, type MachineFile } from "../../api/machineChat";
import { nameText } from "../../components/plainText";
import { Icon, useModalFocus } from "../../components/ui";
import { PICTURE_TEXT } from "../../help";

const PICTURES = new Set([
  "image/png",
  "image/jpeg",
  "image/gif",
  "image/webp",
]);

export function Files({
  agentId,
  files,
}: {
  agentId: string;
  files: MachineFile[];
}) {
  const pictures = files.filter((f) => PICTURES.has(f.content_type));
  const others = files.filter((f) => !PICTURES.has(f.content_type));
  return (
    <>
      {pictures.length > 0 ? (
        <ul className="machine-pictures" aria-label="Pictures">
          {pictures.map((f) => (
            <li key={f.id}>
              <Picture file={f} url={machineChatApi.fileUrl(agentId, f.id)} />
            </li>
          ))}
        </ul>
      ) : null}
      {others.length > 0 ? (
        <ul className="machine-files" aria-label="Files">
          {others.map((f) => (
            <li key={f.id}>
              <Icon name="file" size={14} />
              <a
                className="machine-file-name"
                href={machineChatApi.fileUrl(agentId, f.id)}
                download
              >
                {nameText(f.name)}
              </a>
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

function Picture({ file, url }: { file: MachineFile; url: string }) {
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);
  const name = nameText(file.name);
  if (failed)
    return (
      <div className="machine-picture machine-picture-gone">
        <span>{PICTURE_TEXT.gone}</span>
        <a href={url} download>
          {name}
        </a>
      </div>
    );
  return (
    <>
      <button
        type="button"
        className="machine-picture"
        aria-label={`Open the picture ${name}`}
        onClick={() => {
          setOpen(true);
        }}
      >
        <img
          src={url}
          alt=""
          decoding="async"
          onError={() => {
            setFailed(true);
          }}
        />
      </button>
      {open ? (
        <LargePicture
          name={name}
          url={url}
          onClose={() => {
            setOpen(false);
          }}
        />
      ) : null}
    </>
  );
}

/** The picture over the whole window. A row of the chat has a transform, so a fixed
 * box inside it would not fill the window. */
function LargePicture({
  name,
  url,
  onClose,
}: {
  name: string;
  url: string;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const onKeyDown = useModalFocus(ref, onClose);
  return createPortal(
    <div
      ref={ref}
      className="picture-large"
      role="dialog"
      aria-modal="true"
      aria-label={name}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <div className="picture-large-bar">
        <span className="picture-large-name">{name}</span>
        <a className="button" href={url} download>
          Download
        </a>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
      <div className="picture-large-view" onClick={onClose}>
        <img src={url} alt={name} />
      </div>
    </div>,
    document.body,
  );
}
