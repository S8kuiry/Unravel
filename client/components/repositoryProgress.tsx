"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "@/context/AuthContext";
import {
  IndexProgress,
  streamRepositoryIndexProgress,
} from "@/api/sse";
import {
  getRepositoryIndexStatus,
  IndexStatusState,
  startRepositoryIndexing,
} from "@/api/ingestion";

interface RepositoryIndexPageProps {
  repoId?: string;
  branch: string;
}

const MAX_RETRIES = 10;
const BASE_RETRY_DELAY_MS = 2000;

// Swaps text with a fade, at most once per `interval` ms,
// so fast-firing file events don't flicker.
function useCyclingText(target: string, interval = 900) {
  const [shown, setShown] = useState(target);
  const [visible, setVisible] = useState(true);
  const latest = useRef(target);
  const shownRef = useRef(target);
  latest.current = target;

  useEffect(() => {
    const id = setInterval(() => {
      if (latest.current === shownRef.current) return;
      setVisible(false);
      setTimeout(() => {
        shownRef.current = latest.current;
        setShown(latest.current);
        setVisible(true);
      }, 200);
    }, interval);
    return () => clearInterval(id);
  }, [interval]);

  return { shown, visible };
}


export default function RepositoryIndexPage({
  repoId,
  branch,
}: RepositoryIndexPageProps) {
  const { getAuthToken } = useAuth();

  const [progress, setProgress] = useState<IndexProgress | null>(null);
  const [status, setStatus] = useState("Checking...");
  const [indexState, setIndexState] = useState<IndexStatusState>("idle");
  const [changedFiles, setChangedFiles] = useState<string[]>([]);
  const [totalBranchFiles, setTotalBranchFiles] = useState(0);
  const [warningDismissed, setWarningDismissed] = useState(false);
  const [startingIndex, setStartingIndex] = useState(false);
  const [activeFile, setActiveFile] = useState("");
  const [retryCount, setRetryCount] = useState(0);

  const controllerRef = useRef<AbortController | null>(null);
  const mountRef = useRef(true);
  const retryTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const cleanup = useCallback(() => {
    if (retryTimeoutRef.current) {
      clearTimeout(retryTimeoutRef.current);
      retryTimeoutRef.current = null;
    }
    if (controllerRef.current) {
      controllerRef.current.abort();
      controllerRef.current = null;
    }
  }, []);

  const startProgressStream = useCallback(
    async (isRetry = false) => {
      if (!mountRef.current || !repoId) return;

      cleanup();

      const controller = new AbortController();
      controllerRef.current = controller;

      try {
        const token = await getAuthToken();

        if (!mountRef.current || controller.signal.aborted) return;

        if (!token) {
          setStatus("Authentication required");
          return;
        }

        if (!isRetry) {
          setStatus("Connecting...");
          setRetryCount(0);
        }

        await streamRepositoryIndexProgress(
          token,
          repoId,
          branch,
          {
            onConnected: () => {
              if (!mountRef.current || controller.signal.aborted) return;
              setStatus("Connected");
              setRetryCount(0);
            },

            onProgress: (data) => {
              if (!mountRef.current || controller.signal.aborted) return;
              setProgress(data);
              if (data.finished) setStatus("Finished");
            },

            onJobStarted: (data) => {
              if (!mountRef.current || controller.signal.aborted) return;
              setActiveFile(data.path);
            },

            onJobCompleted: (data) => {
              if (!mountRef.current || controller.signal.aborted) return;
              console.log("Completed:", data.path);
            },

            onJobFailed: (data) => {
              if (!mountRef.current || controller.signal.aborted) return;
              console.error("Failed:", data.path);
            },

            onJobSkipped: (data) => {
              if (!mountRef.current || controller.signal.aborted) return;
              console.log("Skipped:", data.path);
            },

            onIndexingCompleted: () => {
              if (!mountRef.current || controller.signal.aborted) return;
              setStatus("Indexing completed successfully");
              setIndexState("indexed");
              setChangedFiles([]);
              setWarningDismissed(false);
            },

            onIndexingFinished: () => {
              if (!mountRef.current || controller.signal.aborted) return;
              setStatus("Indexing finished");
              setIndexState("indexed");
              setChangedFiles([]);
              setWarningDismissed(false);
            },

            onError: (error) => {
              if (!mountRef.current || controller.signal.aborted) return;
              setStatus(error.message);

              if (retryCount < MAX_RETRIES) {
                const delay = Math.min(
                  BASE_RETRY_DELAY_MS * 2 ** retryCount,
                  30000
                );
                setStatus(`Reconnecting in ${Math.round(delay / 1000)}s…`);
                retryTimeoutRef.current = setTimeout(() => {
                  if (mountRef.current) {
                    setRetryCount((c) => c + 1);
                    startProgressStream(true);
                  }
                }, delay);
              } else {
                setStatus("Connection lost. Refresh to retry.");
              }
            },
          },
          controller.signal
        );
      } catch (error) {
        if (!mountRef.current || controller.signal.aborted) return;

        if (error instanceof Error && error.name === "AbortError") {
          return;
        }

        setStatus(
          error instanceof Error ? error.message : "Something went wrong"
        );

        if (retryCount < MAX_RETRIES) {
          const delay = Math.min(
            BASE_RETRY_DELAY_MS * 2 ** retryCount,
            30000
          );
          setStatus(`Reconnecting in ${Math.round(delay / 1000)}s…`);
          retryTimeoutRef.current = setTimeout(() => {
            if (mountRef.current) {
              setRetryCount((c) => c + 1);
              startProgressStream(true);
            }
          }, delay);
        } else {
          setStatus("Connection lost. Refresh to retry.");
        }
      }
    },
    [repoId, branch, getAuthToken, retryCount, cleanup]
  );

  const handleStartIndexing = useCallback(async () => {
    if (!repoId || startingIndex) return;
    setStartingIndex(true);
    try {
      const token = await getAuthToken();
      if (!token) {
        setStatus("Authentication required");
        return;
      }
      setIndexState("indexing");
      setProgress(null);
      setStatus("Starting indexing...");
      await startRepositoryIndexing(token, repoId, branch);
      if (!mountRef.current) return;
      startProgressStream(false);
    } catch (err) {
      if (!mountRef.current) return;
      setStatus(err instanceof Error ? err.message : "Failed to start indexing");
    } finally {
      if (mountRef.current) setStartingIndex(false);
    }
  }, [repoId, branch, getAuthToken, startingIndex, startProgressStream]);

  useEffect(() => {
    mountRef.current = true;
    setWarningDismissed(false);
    setProgress(null);
    setActiveFile("");
    setRetryCount(0);

    if (!repoId) {
      setStatus("Waiting for repository...");
      setIndexState("idle");
      setChangedFiles([]);
      cleanup();
      return;
    }

    let cancelled = false;
    (async () => {
      try {
        const token = await getAuthToken();
        if (!token || cancelled || !mountRef.current) return;
        const res = await getRepositoryIndexStatus(token, repoId, branch);
        if (cancelled || !mountRef.current) return;

        setIndexState(res.status);
        setChangedFiles(res.changed_files);
        setTotalBranchFiles(res.total_files);

        if (res.status === "indexing") {
          startProgressStream(false);
        } else {
          cleanup();
        }
      } catch (err) {
        if (cancelled || !mountRef.current) return;
        setStatus(err instanceof Error ? err.message : "Failed to check status");
      }
    })();

    return () => {
      cancelled = true;
      mountRef.current = false;
      cleanup();
    };
  }, [repoId, branch, getAuthToken, startProgressStream, cleanup]);

  const isDone =
    indexState === "indexed" ||
    !!progress?.finished ||
    progress?.progress === 100 ||
    status === "Indexing completed successfully" ||
    status === "Indexing finished";

  const hasProgress = progress !== null && progress.total_files > 0;
  const displayTotalFiles = progress?.total_files ?? totalBranchFiles;

  const liveText = activeFile
    ? activeFile.split("/").slice(-2).join("/")
    : status;

  const { shown, visible } = useCyclingText(liveText);
  const pct = Math.round(progress?.progress ?? 0);

  return (
    <div className="relative inline-flex items-center gap-2">
      {indexState === "idle" && !isDone ? (
        <div className="inline-flex h-6 items-center gap-2 px-1 text-xs">
          <span className="inline-flex items-center gap-1 rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-400">
            <span>⚠</span>
            <span>Repo not indexed · Click Index</span>
          </span>
          <button
            type="button"
            onClick={handleStartIndexing}
            disabled={!repoId || startingIndex}
            className="inline-flex h-6 items-center gap-1.5  px-2 text-xs font-medium text-[#F5A524] transition-colors hover:bg-[#F5A524]/20 hover:text-[#FBBF4D] disabled:opacity-50"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-[#F5A524]" />
            <span>{startingIndex ? "Starting..." : "Index"}</span>
          </button>
          {warningDismissed && (
            <button
              type="button"
              onClick={() => setWarningDismissed(false)}
              title="Show indexing notice"
              className="text-amber-400/80 hover:text-amber-300"
            >
              ⓘ
            </button>
          )}
        </div>
      ) : indexState === "stale" && !isDone ? (
        <div className="inline-flex h-6 items-center gap-2 px-1 text-xs">
          <span className="inline-flex items-center gap-1 rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-400">
            <span>⚠</span>
            <span>
              {changedFiles.length > 0
                ? `${changedFiles.length} ${changedFiles.length === 1 ? "file" : "files"} changed`
                : "Index outdated"}
            </span>
          </span>
          <button
            type="button"
            onClick={handleStartIndexing}
            disabled={!repoId || startingIndex}
            className="inline-flex h-6 items-center gap-1.5  px-2 text-xs font-medium text-amber-400 transition-colors hover:bg-amber-500/20 hover:text-amber-300 disabled:opacity-50"
          >
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400 animate-pulse" />
            <span>{startingIndex ? "Starting..." : "Index"}</span>
          </button>
          {warningDismissed && (
            <button
              type="button"
              onClick={() => setWarningDismissed(false)}
              title="Show changed files"
              className="text-amber-400/80 hover:text-amber-300"
            >
              ⓘ
            </button>
          )}
        </div>
      ) : (
        <div
          className={`relative inline-flex h-6 py-2 items-center gap-2 overflow-hidden px-2 text-xs backdrop-blur ${
            isDone ? "" : "w-50"
          }`}
        >
          {isDone && (hasProgress || displayTotalFiles > 0) ? (
            <>
              <svg
                className="h-3.5 w-3.5 shrink-0 text-emerald-400"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth={2.5}
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M20 6 9 17l-5-5" />
              </svg>
              <span className="font-medium text-neutral-200">Indexed</span>
              <span className="text-neutral-500">
                · {displayTotalFiles} files
              </span>
            </>
          ) : (
            <>
              <span className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-neutral-400" />
              <span
                className={`text-xs min-w-0 flex-1 truncate font-mono text-neutral-400 transition-all duration-200 ${
                  visible ? "translate-y-0 opacity-100" : "translate-y-1 opacity-0"
                }`}
              >
                {shown}
              </span>
              {(progress?.failed_files ?? 0) > 0 && (
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500/80" />
              )}
              <span className="shrink-0 tabular-nums text-neutral-500">{pct}%</span>

              {/* progress line hugging the bottom edge of the pill */}
              <div className="absolute inset-x-0 bottom-0 h-px bg-white/10">
                <div
                  className="h-full bg-neutral-300 transition-[width] duration-500 ease-out"
                  style={{ width: `${pct}%` }}
                />
              </div>
            </>
          )}
        </div>
      )}

      {indexState === "idle" && !isDone && !warningDismissed && (
        <div
          role="alert"
          className="absolute right-0 top-full z-50 mt-4 w-90 rounded-lg border border-amber-500/40 bg-[#181614] p-3 text-xs text-neutral-200 shadow-xl"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-1.5 font-medium text-amber-400">
              <span>⚠</span>
              <span>Repo not indexed</span>
            </div>
            <button
              type="button"
              onClick={() => setWarningDismissed(true)}
              aria-label="Dismiss warning"
              className="rounded px-1 text-neutral-400 hover:bg-white/10 hover:text-neutral-200"
            >
              ×
            </button>
          </div>
          <p className="mt-1.5 text-neutral-400">
            This branch has not been indexed yet. Click{" "}
            <button
              type="button"
              onClick={handleStartIndexing}
              className="font-medium text-[#F5A524] underline hover:text-[#FBBF4D]"
            >
              Index
            </button>{" "}
            to chunk and embed its files.
          </p>
        </div>
      )}

      {indexState === "stale" && !isDone && !warningDismissed && (
        <div
          role="alert"
          className="absolute right-0 top-full z-50 mt-4 w-90 rounded-lg border border-amber-500/40 bg-[#181614] p-3 text-xs text-neutral-200 shadow-amber-600/40 shadow-lg "
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-1.5 font-medium text-amber-600 animate-pulse">
              <span>⚠</span>
              <span className="">Indexing required</span>
            </div>
            <button
              type="button"
              onClick={() => setWarningDismissed(true)}
              aria-label="Dismiss warning"
              className="rounded px-1 text-neutral-400 hover:bg-white/10 hover:text-neutral-200"
            >
              ×
            </button>
          </div>
          <p className="mt-1.5 text-neutral-400">
            {changedFiles.length > 0
              ? `SHA mismatch in ${changedFiles.length} ${
                  changedFiles.length === 1 ? "file" : "files"
                }. Click `
              : "File SHAs have changed since last index. Click "}
            <button
              type="button"
              onClick={handleStartIndexing}
              className="font-medium text-amber-400 underline hover:text-amber-300"
            >
              Index
            </button>{" "}
            to update embeddings:
          </p>
          {changedFiles.length > 0 && (
            <ul className="mt-2 max-h-32 space-y-1 overflow-y-auto rounded bg-black/30 p-2 font-mono text-[11px] text-neutral-300">
              {changedFiles.slice(0, 20).map((file) => (
                <li key={file} className="truncate" title={file}>
                  {file}
                </li>
              ))}
              {changedFiles.length > 20 && (
                <li className="text-neutral-500">
                  ...and {changedFiles.length - 20} more files
                </li>
              )}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}