import { useId } from "react";
import type { Capabilities, ModelProfileId } from "./api";
import styles from "./workspace.module.css";

export type ModelChoice = "none" | "model" | ModelProfileId;

export function activeModelChoice(capabilities: Capabilities | undefined, choice: ModelChoice | undefined): ModelChoice {
  const profiles = capabilities?.models;
  if (!profiles) {
    return capabilities?.model && choice !== "none" ? "model" : "none";
  }

  if (choice === "none") return choice;
  if (choice && profiles.some((profile) => profile.id === choice)) return choice;
  const defaultId = capabilities?.default_model_profile ?? "api";
  return profiles.some((profile) => profile.id === defaultId) ? defaultId : "none";
}

export function modelProfile(choice: ModelChoice): ModelProfileId | undefined {
  return choice === "none" || choice === "model" ? undefined : choice;
}

export function modelDisplay(label: string, profile?: ModelProfileId | null) {
  const kind = profile === "local" ? "本地" : profile ? "远程 API" : "";
  return kind ? kind + " · " + label : label;
}

export function ModelSelect({
  capabilities, choice, onChange, label, offlineLabel, disabled,
}: {
  capabilities: Capabilities | undefined;
  choice: ModelChoice;
  onChange: (choice: ModelChoice) => void;
  label: string;
  offlineLabel: string;
  disabled?: boolean;
}) {
  const profiles = capabilities?.models;
  const descriptionId = useId();
  const remote = profiles?.some((profile) => profile.id === choice && profile.kind === "api");
  return (
    <label>
      {label}
      <select value={choice} disabled={disabled} aria-label={label} aria-describedby={remote ? descriptionId : undefined}
        onChange={(event) => onChange(event.currentTarget.value as ModelChoice)}>
        <option value="none">{offlineLabel}</option>
        {profiles?.map((profile) => (
          <option key={profile.id} value={profile.id}>{modelDisplay(profile.label, profile.kind)}</option>
        ))}
        {!profiles && capabilities?.model && <option value="model">{capabilities.model}</option>}
        {!profiles?.length && !(capabilities?.model && !profiles) &&
          <option value="unconfigured" disabled>模型（未配置）</option>}
      </select>
      {remote && <span id={descriptionId} className={styles.help}>
        远程模型会处理问题及取证所需的论文摘录。
      </span>}
    </label>
  );
}
