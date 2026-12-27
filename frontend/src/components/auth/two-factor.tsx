"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Field, input, primaryButton, secondaryButton, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { CodeBlock } from "@/components/ui";
import { api, ApiError, type TwoFactorSetup as Setup } from "@/lib/api";

/** A code from the authenticator app, or a backup code when the device is not at hand. */
export function CodeField({
  value,
  onChange,
  backup = true,
  autoFocus = false,
}: {
  value: string;
  onChange: (value: string) => void;
  backup?: boolean;
  autoFocus?: boolean;
}) {
  const [useBackup, setUseBackup] = useState(false);
  return (
    <div className="flex flex-col gap-2">
      <Field
        key={useBackup ? "backup" : "app"}
        label={useBackup ? "Backup code" : "Code"}
        hint={useBackup ? "One of the codes you saved. Each works once" : "The 6 digits in your authenticator app"}
      >
        <input
          className={`${input} font-mono`}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          inputMode={useBackup ? "text" : "numeric"}
          autoComplete={useBackup ? "off" : "one-time-code"}
          autoCapitalize="none"
          spellCheck={false}
          maxLength={useBackup ? 24 : 8}
          autoFocus={autoFocus || useBackup}
          required
        />
      </Field>
      {backup && (
        <button
          type="button"
          className={`${textAction} self-start`}
          onClick={() => {
            setUseBackup(!useBackup);
            onChange("");
          }}
        >
          {useBackup ? "Use your authenticator app" : "Use a backup code"}
        </button>
      )}
    </div>
  );
}

/** Password, then the QR code and the first code, then the backup codes. */
export function TwoFactorSetup({ onDone, onCancel }: { onDone: () => void; onCancel?: () => void }) {
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const start = useMutation({
    mutationFn: () => api.startTwoFactor(password),
    onSuccess: () => setPassword(""),
  });
  const confirm = useMutation({
    mutationFn: () => api.confirmTwoFactor(code),
    onError: (error) => {
      setCode("");
      if (error instanceof ApiError && error.status === 409) start.reset(); // the key expired
    },
  });
  const error = start.error ?? confirm.error;
  const cancel = onCancel && (
    <button type="button" className={secondaryButton} onClick={onCancel}>
      Cancel
    </button>
  );

  if (confirm.data) return <BackupCodes codes={confirm.data.codes} onDone={onDone} />;

  if (!start.data)
    return (
      <form
        className="flex max-w-md flex-col gap-4"
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          start.mutate();
        }}
      >
        <Field label="Confirm your password">
          <input
            className={input}
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            autoFocus
            required
          />
        </Field>
        {error && <p role="alert" className="text-sm text-danger">{error.message}</p>}
        <div className="flex gap-3">
          <button type="submit" className={primaryButton} disabled={start.isPending}>
            {start.isPending ? "Checking" : "Continue"}
          </button>
          {cancel}
        </div>
      </form>
    );

  return (
    <form
      className="flex flex-col gap-5"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        confirm.mutate();
      }}
    >
      <ScanStep setup={start.data} />
      <div className="max-w-md">
        <CodeField value={code} onChange={setCode} backup={false} autoFocus />
      </div>
      {error && <p role="alert" className="text-sm text-danger">{error.message}</p>}
      <div className="flex gap-3">
        <button type="submit" className={primaryButton} disabled={confirm.isPending}>
          {confirm.isPending ? "Checking" : "Turn On"}
        </button>
        {cancel}
      </div>
    </form>
  );
}

function ScanStep({ setup }: { setup: Setup }) {
  return (
    <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:gap-5">
      <QrCode rows={setup.qr} />
      <div className="flex min-w-0 flex-1 flex-col gap-3 text-sm text-muted">
        <p>
          Scan this with an authenticator app, such as Google Authenticator, 1Password or Authy, then
          type the code it shows.
        </p>
        <p>No camera? Add an account by hand with this key:</p>
        <CodeBlock text={setup.secret} className="whitespace-pre-wrap break-all" />
      </div>
    </div>
  );
}

/** Always black on white with a margin, in the dark theme too: scanners need the contrast. */
function QrCode({ rows }: { rows: string[] }) {
  const margin = 4;
  const size = rows.length + margin * 2;
  const path = rows
    .flatMap((row, y) => [...row].map((dark, x) => (dark === "1" ? `M${x + margin} ${y + margin}h1v1h-1z` : "")))
    .join("");
  return (
    <svg
      viewBox={`0 0 ${size} ${size}`}
      role="img"
      aria-label="QR code for your authenticator app"
      shapeRendering="crispEdges"
      className="h-48 w-48 shrink-0 rounded-lg border border-border bg-white"
    >
      <path d={path} className="fill-black" />
    </svg>
  );
}

/** The backup codes, shown once. */
export function BackupCodes({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  const toast = useToast();
  const text = `${codes.join("\n")}\n`;
  const copy = () =>
    navigator.clipboard
      ?.writeText(text)
      .then(() => toast("Backup codes copied"))
      .catch(() => toast.error("Could not copy. Select the codes and copy them by hand"));
  const download = () => {
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "kubeiq-backup-codes.txt";
    link.click();
    URL.revokeObjectURL(url);
  };
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-3 rounded-md border border-accent/40 bg-accent/5 px-4 py-3">
        <p className="text-sm text-fg">
          Save these backup codes somewhere other than your phone. Each one signs you in once if you
          lose it.
        </p>
        <ul className="grid gap-x-6 gap-y-1.5 font-mono text-sm sm:grid-cols-2">
          {codes.map((code) => (
            <li key={code}>{code}</li>
          ))}
        </ul>
        <span className="text-xs text-subtle">They will not be shown again.</span>
      </div>
      <div className="flex flex-wrap gap-3">
        <button type="button" className={primaryButton} onClick={onDone}>
          I Saved Them
        </button>
        <button type="button" className={secondaryButton} onClick={copy}>
          Copy
        </button>
        <button type="button" className={secondaryButton} onClick={download}>
          Download
        </button>
      </div>
    </div>
  );
}
