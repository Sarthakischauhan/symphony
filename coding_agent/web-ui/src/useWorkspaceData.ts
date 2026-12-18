import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

export type WorkspaceChangeFile = {
  path: string;
  status: "added" | "modified" | "deleted" | "renamed";
  added: number;
  removed: number;
  diff: string;
};

export type WorkspaceChanges = {
  branch: string;
  total_added: number;
  total_removed: number;
  files: WorkspaceChangeFile[];
};

export type WorkspaceFileNode = {
  name: string;
  path: string;
  kind: "file" | "directory";
  status?: "added" | "modified" | "deleted" | "renamed";
  children?: WorkspaceFileNode[];
};

export type WorkspaceFileTree = {
  root: string;
  nodes: WorkspaceFileNode[];
};

export type WorkspaceFileContent = {
  path: string;
  size: number;
  content: string;
};

export function useWorkspaceData(refreshKey: number | string) {
  const [changes, setChanges] = useState<WorkspaceChanges | null>(null);
  const [files, setFiles] = useState<WorkspaceFileTree | null>(null);

  const refreshWorkspace = useCallback(() => {
    api<WorkspaceChanges>("workspace/changes")
      .then((data) => {
        if (data && Array.isArray(data.files)) setChanges(data);
      })
      .catch(() => {});
    api<WorkspaceFileTree>("workspace/files")
      .then((data) => {
        if (data && Array.isArray(data.nodes)) setFiles(data);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    refreshWorkspace();
  }, [refreshWorkspace, refreshKey]);

  return { changes, files, refreshWorkspace };
}
