import { useState } from "react";
import { downloadArtifact } from "./api";

/** Native download links cannot attach the service token. */
export function ArtifactButton(props: {
  className: string;
  path: string;
  filename: string;
  type: Parameters<typeof downloadArtifact>[2];
  children: string;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function save() {
    setPending(true);
    setError("");
    try {
      await downloadArtifact(props.path, props.filename, props.type);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Download failed.");
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      <button
        type="button"
        className={props.className}
        onClick={save}
        disabled={pending}
      >
        {pending ? "Downloading…" : props.children}
      </button>
      {error && (
        <span role="alert" className="ws-error">
          {error}
        </span>
      )}
    </>
  );
}
