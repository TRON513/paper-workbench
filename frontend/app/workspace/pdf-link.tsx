"use client";

import { createContext, useContext } from "react";
import type { AnchorHTMLAttributes } from "react";

import { apiBase, projectPath, versionPath } from "./api";

export type PdfTarget = { versionId: string; title?: string; page?: number };

export const PdfReaderContext = createContext<{
  projectId: string;
  open: (target: PdfTarget, opener?: HTMLElement) => void;
} | null>(null);

type LinkProps = Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href" | "onClick">;

export function PdfLink({ projectId, versionId, title, page, ...props }: LinkProps & PdfTarget & {
  projectId: string;
}) {
  const reader = useContext(PdfReaderContext);
  return <a {...props} title={title}
    href={apiBase() + versionPath(projectId, versionId) + "/pdf" + (page ? "#page=" + page : "")}
    target="_blank" rel="noreferrer"
    onClick={(event) => {
      if (reader?.projectId !== projectId || event.defaultPrevented || event.button !== 0 ||
          event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      reader.open({ versionId, title, page }, event.currentTarget);
    }} />;
}

export function PdfPathLink({ path, projectId, children, ...props }: LinkProps & { path: string; projectId?: string }) {
  const reader = useContext(PdfReaderContext);
  // Standalone report components still render their own PDF links outside the workspace.
  const match = /^\/api\/v1\/projects\/([\w-]+)\/versions\/([\w-]+)\/pdf(?:#page=([1-9]\d*))?$/.exec(path);
  if (!match) return <span>{children}</span>;
  const [, pathProject, versionId, pageString] = match;
  const currentProject = projectId ?? reader?.projectId ?? pathProject;
  if (!path.startsWith(projectPath(currentProject) + "/versions/")) return <span>{children}</span>;
  return <PdfLink {...props} projectId={currentProject} versionId={versionId} page={Number(pageString) || undefined}>
    {children}
  </PdfLink>;
}
