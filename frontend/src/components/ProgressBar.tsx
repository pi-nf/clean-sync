import React, { useState, useEffect, useRef } from 'react';
import {
  Loader2,
  X,
  ChevronDown,
  ChevronUp,
  Copy,
  CheckCircle2,
  UploadCloud,
  Trash2,
  Check,
  Square,
  FolderClock,
  Zap,
} from 'lucide-react';
import { formatBytes } from '../utils/formatters';
import { useLiveProgress, type ProgressStore } from '../hooks/useCardData';
import type { ProgressState, UploadQueueItem } from '../types';

interface ProgressBarProps {
  store: ProgressStore;
  uploadQueue?: UploadQueueItem[];
  onRemoveQueuedUpload?: (itemId: string) => void;
  onClearUploadQueue?: () => void;
}

interface ProgressCardProps {
  progress: ProgressState;
  uploadQueue?: UploadQueueItem[];
  onRemoveQueuedUpload?: (itemId: string) => void;
  onClearUploadQueue?: () => void;
  onDismiss: () => void;
  onCancel?: (mode: 'graceful' | 'force') => void;
}

const SCROLL_IDLE_COOLDOWN_MS = 5000;

function formatETA(seconds?: number): string {
  if (seconds === undefined || seconds === null || !Number.isFinite(seconds) || seconds <= 0) {
    return 'Estimating...';
  }
  const rounded = Math.round(seconds);
  if (rounded <= 0) return 'Estimating...';
  if (rounded < 60) return `About ${rounded} second${rounded === 1 ? '' : 's'}`;
  const mins = Math.floor(rounded / 60);
  const secs = rounded % 60;
  if (secs === 0) return `About ${mins} minute${mins === 1 ? '' : 's'}`;
  return `About ${mins}m ${secs}s`;
}

const ProgressCard: React.FC<ProgressCardProps> = React.memo(({
  progress,
  uploadQueue,
  onRemoveQueuedUpload,
  onClearUploadQueue,
  onDismiss,
  onCancel,
}) => {
  const [showDetails, setShowDetails] = useState<boolean>(true);
  const fileListRef = useRef<HTMLDivElement>(null);
  const itemRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const prevCompletedRef = useRef<Set<string>>(new Set(progress.completed_files ?? []));
  const lastUserScrollAtRef = useRef<number>(0);
  const isProgrammaticScrollRef = useRef<boolean>(false);
  const programmaticResetTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (programmaticResetTimerRef.current !== null) {
        window.clearTimeout(programmaticResetTimerRef.current);
      }
    };
  }, []);

  const handleFileListScroll = () => {
    if (!isProgrammaticScrollRef.current) {
      lastUserScrollAtRef.current = Date.now();
    }
  };

  const handleFileListUserInteract = () => {
    isProgrammaticScrollRef.current = false;
    lastUserScrollAtRef.current = Date.now();
  };

  useEffect(() => {
    const currentCompleted = progress.completed_files ?? [];
    const newlyCompleted = currentCompleted.filter((f) => !prevCompletedRef.current.has(f));
    prevCompletedRef.current = new Set(currentCompleted);

    if (newlyCompleted.length === 0) return;
    if (Date.now() - lastUserScrollAtRef.current < SCROLL_IDLE_COOLDOWN_MS) return;

    const targetName = newlyCompleted[newlyCompleted.length - 1];
    const el = itemRefs.current.get(targetName);
    const container = fileListRef.current;
    if (!el || !container) return;

    const containerRect = container.getBoundingClientRect();
    const elRect = el.getBoundingClientRect();
    const targetTop =
      container.scrollTop +
      (elRect.top - containerRect.top) -
      container.clientHeight / 2 +
      elRect.height / 2;

    isProgrammaticScrollRef.current = true;
    if (programmaticResetTimerRef.current !== null) {
      window.clearTimeout(programmaticResetTimerRef.current);
    }
    container.scrollTo({ top: Math.max(0, targetTop), behavior: 'smooth' });
    programmaticResetTimerRef.current = window.setTimeout(() => {
      isProgrammaticScrollRef.current = false;
      programmaticResetTimerRef.current = null;
    }, 650);
  }, [progress.completed_files]);

  const isUpload = progress.type === 'upload_drive';
  const isCopy = progress.type === 'copy';
  const isSmartSync = progress.type === 'smart_sync';
  const isDelete = progress.type === 'delete';
  const isTransfer = isUpload || isCopy || isSmartSync;

  const currentSpeed =
    typeof progress.speed_mb_s === 'number' && Number.isFinite(progress.speed_mb_s)
      ? progress.speed_mb_s
      : 0;
  const safePercent = Number.isFinite(progress.percent) ? progress.percent : 0;
  const currentPct = Math.min(100, Math.max(0, safePercent));
  const displayPct = currentPct >= 100 ? 100 : Math.min(99, Math.floor(currentPct));

  const graphWidth = 360;
  const graphHeight = 70;
  const topPad = 10;
  const bottomPad = 6;
  const usableHeight = graphHeight - topPad - bottomPad;

  const samples = (progress.speed_samples ?? []).map((s) => ({
    percent: Number.isFinite(s.percent) ? Math.min(100, Math.max(0, s.percent)) : 0,
    speed: Number.isFinite(s.speed) && s.speed >= 0 ? s.speed : 0,
  }));
  const peakSpeed = samples.reduce((max, s) => Math.max(max, s.speed), Math.max(currentSpeed, 10));
  const maxScale = Math.max(peakSpeed * 1.25, 25);

  const getY = (speed: number) => {
    const safeSpeed = Number.isFinite(speed) ? speed : 0;
    const clamped = Math.min(Math.max(0, safeSpeed), maxScale);
    return graphHeight - bottomPad - (clamped / maxScale) * usableHeight;
  };

  const currentX = (currentPct / 100) * graphWidth;

  let linePathD = '';
  let areaPathD = '';
  let headY = getY(currentSpeed);

  if (currentX > 0) {
    if (samples.length === 0) {
      const flatY = getY(currentSpeed);
      linePathD = `M 0,${flatY.toFixed(1)} L ${currentX.toFixed(1)},${flatY.toFixed(1)}`;
      areaPathD = `${linePathD} L ${currentX.toFixed(1)},${graphHeight} L 0,${graphHeight} Z`;
      headY = flatY;
    } else if (samples.length === 1) {
      const y0 = getY(samples[0].speed);
      linePathD = `M 0,${y0.toFixed(1)} L ${currentX.toFixed(1)},${y0.toFixed(1)}`;
      areaPathD = `${linePathD} L ${currentX.toFixed(1)},${graphHeight} L 0,${graphHeight} Z`;
      headY = y0;
    } else {
      const pts = samples.map((s) => ({
        x: (Math.min(100, Math.max(0, s.percent)) / 100) * graphWidth,
        y: getY(s.speed),
      }));
      if (pts[0].x > 0) {
        pts.unshift({ x: 0, y: pts[0].y });
      }
      const lastPt = pts[pts.length - 1];
      if (currentX > lastPt.x) {
        pts.push({ x: currentX, y: getY(currentSpeed) });
      } else {
        pts[pts.length - 1] = { x: currentX, y: getY(currentSpeed) };
      }
      linePathD = `M ${pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' L ')}`;
      areaPathD = `${linePathD} L ${currentX.toFixed(1)},${graphHeight} L 0,${graphHeight} Z`;
      headY = pts[pts.length - 1].y;
    }
  }

  const dotX = Math.min(graphWidth - 4.5, Math.max(4.5, currentX));
  const dotY = Math.min(graphHeight - 4.5, Math.max(4.5, headY));

  const gradientId = `speedAreaGradient-${(progress.job_id || progress.type || 'transfer').replace(/[^a-zA-Z0-9_-]/g, '_')}`;

  const rawTransferred =
    progress.uploaded_bytes !== undefined ? progress.uploaded_bytes : progress.copied_bytes;
  const transferredBytes =
    typeof rawTransferred === 'number' && Number.isFinite(rawTransferred) && rawTransferred > 0
      ? rawTransferred
      : 0;
  const totalBytes =
    typeof progress.total_bytes === 'number' && Number.isFinite(progress.total_bytes) && progress.total_bytes > 0
      ? progress.total_bytes
      : 0;
  const remainingBytes = Math.max(0, totalBytes - transferredBytes);
  const safeTotalItems =
    typeof progress.total === 'number' && Number.isFinite(progress.total) ? progress.total : 0;
  const safeCurrentItems =
    typeof progress.current === 'number' && Number.isFinite(progress.current) ? progress.current : 0;
  const itemsRemaining = Math.max(0, safeTotalItems - safeCurrentItems);

  return (
    <div
      role="status"
      aria-live="polite"
      className="pointer-events-auto w-[calc(100vw-3rem)] max-w-[380px] sm:w-[420px] sm:max-w-[420px] bg-[#0b0b0c] border border-[#27272a] rounded p-4 animate-in slide-in-from-bottom duration-200 font-sans"
    >
      {/* Header */}
      <div className="flex items-center justify-between border-b border-[#27272a] pb-2.5">
        <div className="flex items-center space-x-2.5 min-w-0">
          {isDelete ? (
            <div className="p-1.5 rounded bg-[#121214] border border-[#27272a] text-[#e5484d] shrink-0">
              <Trash2 className="w-4 h-4" />
            </div>
          ) : isSmartSync ? (
            <div className="p-1.5 rounded bg-[#121214] border border-[#3f3f46] text-[#ededed] shrink-0">
              <Zap className="w-4 h-4 text-[#4cc38a]" />
            </div>
          ) : isUpload ? (
            <div className="p-1.5 rounded bg-[#121214] border border-[#27272a] text-[#a78bfa] shrink-0">
              <UploadCloud className="w-4 h-4" />
            </div>
          ) : isCopy ? (
            <div className="p-1.5 rounded bg-[#121214] border border-[#27272a] text-[#60a5fa] shrink-0">
              <Copy className="w-4 h-4" />
            </div>
          ) : currentPct >= 100 ? (
            <CheckCircle2 className="w-4 h-4 text-[#4cc38a] shrink-0" />
          ) : (
            <Loader2 className="w-4 h-4 text-[#ededed] animate-spin shrink-0" />
          )}

          <div className="min-w-0">
            <h3 className="text-sm font-semibold text-[#ededed] tracking-tight truncate">
              {isTransfer ? `${displayPct}% complete` : progress.title}
            </h3>
            {isTransfer && (
              <span className="text-[10px] text-[#8e8e98] font-mono block truncate" title={progress.detail || progress.title}>
                {progress.title}
                {progress.source_label ? ` • ${progress.source_label}` : ''}
              </span>
            )}
          </div>
        </div>

        <div className="flex items-center space-x-1 shrink-0">
          {isTransfer && currentPct < 100 && onCancel && (
            <button
              type="button"
              onClick={() => onCancel(progress.stop_mode === 'graceful' ? 'force' : 'graceful')}
              disabled={progress.stop_mode === 'force'}
              aria-label={
                progress.stop_mode === 'force'
                  ? 'Stopping transfer'
                  : progress.stop_mode === 'graceful'
                  ? 'Force stop in-progress transfer'
                  : 'Stop transfer after current file finishes'
              }
              className={`flex items-center space-x-1 px-2 py-1 rounded border text-[11px] font-medium transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed mr-1 ${
                progress.stop_mode === 'graceful'
                  ? 'bg-[#1c1c1f] hover:bg-[#27272a] border-[#d9a036] hover:border-[#e5484d] text-[#d9a036] hover:text-[#e5484d]'
                  : 'bg-[#121214] hover:bg-[#1c1c1f] border-[#27272a] hover:border-[#e5484d] text-[#e5484d]'
              }`}
              title={
                progress.stop_mode === 'force'
                  ? 'Stopping transfer...'
                  : progress.stop_mode === 'graceful'
                  ? 'Finishing current file(s). Click again to abort immediately'
                  : 'Stop after finishing current file(s)'
              }
            >
              {progress.stop_mode === 'force' ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <Square className="w-2.5 h-2.5 fill-current" />
              )}
              <span>
                {progress.stop_mode === 'force'
                  ? 'Stopping...'
                  : progress.stop_mode === 'graceful'
                  ? 'Force Stop'
                  : 'Stop'}
              </span>
            </button>
          )}
          {isTransfer && (
            <button
              type="button"
              onClick={() => setShowDetails((v) => !v)}
              aria-label={showDetails ? 'Show fewer transfer details' : 'Show more transfer details'}
              className="text-[#8e8e98] hover:text-[#ededed] p-1 rounded hover:bg-[#1c1c1f] transition-colors cursor-pointer"
              title={showDetails ? 'Fewer details' : 'More details'}
            >
              {showDetails ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
            </button>
          )}
          <button
            type="button"
            onClick={onDismiss}
            aria-label="Close progress panel"
            className="text-[#8e8e98] hover:text-[#ededed] p-1 rounded hover:bg-[#1c1c1f] transition-colors cursor-pointer"
            title="Close"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Main Slim Progress Bar */}
      {(!isTransfer || !showDetails) && (
        <div className="mt-3">
          <div className="w-full bg-[#121214] rounded h-2 overflow-hidden border border-[#27272a]">
            <div
              className={`h-full transition-all duration-300 ease-out ${
                isDelete ? 'bg-[#e5484d]' : isSmartSync ? 'bg-[#4cc38a]' : 'bg-[#ededed]'
              }`}
              style={{ width: `${Math.min(100, Math.max(2, currentPct))}%` }}
            />
          </div>
        </div>
      )}

      {/* Transfer Mode: Clean APO Studio Waveform Speed + Progress Graph */}
      {isTransfer && showDetails && (
        <div className="mt-3.5 space-y-3">
          <div className="relative w-full h-[82px] bg-[#000000] border border-[#27272a] rounded overflow-hidden">
            {/* Overall completion backdrop */}
            <div
              className="absolute inset-y-0 left-0 bg-white/[0.04] border-r border-[#3f3f46] pointer-events-none transition-all duration-300"
              style={{ width: `${currentPct}%` }}
            />

            {/* Gridlines */}
            <div className="absolute inset-0 flex flex-col justify-between p-2 pointer-events-none">
              <div className="border-b border-[#18181b] w-full" />
              <div className="border-b border-[#18181b] w-full" />
              <div className="border-b border-[#27272a] w-full" />
            </div>
            <div className="absolute inset-0 flex justify-between px-3 pointer-events-none">
              <div className="border-r border-[#18181b] h-full" />
              <div className="border-r border-[#18181b] h-full" />
              <div className="border-r border-[#18181b] h-full" />
              <div className="border-r border-[#18181b] h-full" />
            </div>

            <svg
              viewBox={`0 0 ${graphWidth} ${graphHeight}`}
              preserveAspectRatio="none"
              className="w-full h-full overflow-hidden relative z-10"
              aria-hidden="true"
            >
              <defs>
                <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#ffffff" stopOpacity="0.16" />
                  <stop offset="100%" stopColor="#ffffff" stopOpacity="0.02" />
                </linearGradient>
              </defs>

              {areaPathD && <path d={areaPathD} fill={`url(#${gradientId})`} />}
              {linePathD && (
                <path
                  d={linePathD}
                  fill="none"
                  stroke="#ededed"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              )}

              {currentX > 0 && (
                <>
                  <line
                    x1={currentX}
                    y1={0}
                    x2={currentX}
                    y2={graphHeight}
                    stroke="#52525b"
                    strokeWidth="1"
                  />
                  <g className="transition-all duration-150">
                    <circle
                      cx={dotX}
                      cy={dotY}
                      r="3.2"
                      fill="#ffffff"
                      stroke="#000000"
                      strokeWidth="1.5"
                    />
                  </g>
                </>
              )}
            </svg>

            <div className="absolute right-2.5 bottom-2 z-20 flex items-center space-x-1.5 bg-[#0b0b0c]/95 px-2 py-0.5 rounded border border-[#27272a]">
              <span className="text-[11px] font-semibold text-[#ededed] font-mono">
                {currentSpeed.toFixed(1)} MB/s
              </span>
            </div>

            <div className="absolute left-2.5 top-1 z-20 text-[9px] font-mono text-[#8e8e98]">
              Peak: {peakSpeed.toFixed(1)} MB/s
            </div>

            {/* Bottom slim completion progress bar */}
            <div className="absolute bottom-0 left-0 right-0 h-[2px] bg-[#121214] pointer-events-none z-20">
              <div
                className="h-full bg-[#ededed] transition-all duration-300"
                style={{ width: `${currentPct}%` }}
              />
            </div>
          </div>

          {isUpload && progress.file_list && progress.file_list.length > 0 && (
            <div className="space-y-1">
              <div className="flex items-center justify-between text-[10px] text-zinc-400 font-medium px-1">
                <span>Upload Queue:</span>
                <span className="font-mono">
                  {progress.completed_files?.length || 0} / {progress.file_list.length} done
                </span>
              </div>

              <div
                ref={fileListRef}
                onScroll={handleFileListScroll}
                onWheel={handleFileListUserInteract}
                onTouchMove={handleFileListUserInteract}
                className="max-h-32 overflow-y-auto space-y-1 p-2 bg-[#080a10] border border-zinc-800/90 rounded-xl font-mono text-xs divide-y divide-zinc-800/40 scrollbar-none"
                style={{
                  scrollBehavior: 'smooth',
                }}
              >
                {progress.file_list.map((fname, idx) => {
                  const isDone = progress.completed_files?.includes(fname);
                  const isActive = progress.active_files?.includes(fname);
                  const rawItemPct = progress.file_percents?.[fname] ?? 0;
                  const itemPct = isDone
                    ? 100
                    : Math.min(100, Math.max(0, Number.isFinite(rawItemPct) ? rawItemPct : 0));

                  return (
                    <div
                      key={`${fname}-${idx}`}
                      ref={(node) => {
                        if (node) {
                          itemRefs.current.set(fname, node);
                        } else {
                          itemRefs.current.delete(fname);
                        }
                      }}
                      className={`flex items-center justify-between py-1 px-1.5 rounded transition-all ${
                        isActive
                          ? 'bg-purple-950/30 text-white font-semibold'
                          : isDone
                          ? 'text-zinc-400'
                          : 'text-zinc-500'
                      }`}
                    >
                      <div className="flex items-center space-x-2 truncate flex-1 mr-2">
                        {isDone ? (
                          <div className="w-3.5 h-3.5 rounded-full bg-emerald-500/20 border border-emerald-500/40 flex items-center justify-center shrink-0">
                            <Check className="w-2.5 h-2.5 text-emerald-400" />
                          </div>
                        ) : isActive ? (
                          <div className="relative w-3.5 h-3.5 shrink-0 flex items-center justify-center">
                            <svg className="w-3.5 h-3.5 -rotate-90" viewBox="0 0 24 24" aria-hidden="true">
                              <circle
                                cx="12"
                                cy="12"
                                r="10"
                                stroke="#3f3f46"
                                strokeWidth="3"
                                fill="none"
                              />
                              <circle
                                cx="12"
                                cy="12"
                                r="10"
                                stroke="#a855f7"
                                strokeWidth="3"
                                fill="none"
                                strokeDasharray={62.8}
                                strokeDashoffset={62.8 * (1 - itemPct / 100)}
                                className="transition-all duration-150"
                              />
                            </svg>
                          </div>
                        ) : (
                          <div className="w-3.5 h-3.5 rounded-full border border-zinc-700 shrink-0" />
                        )}

                        <span className="truncate text-[11px]">{fname}</span>
                      </div>

                      <span className="text-[10px] shrink-0 font-sans">
                        {isDone ? (
                          <span className="text-emerald-400 font-medium">Done</span>
                        ) : isActive ? (
                          <span className="text-purple-300 font-mono font-bold">{Math.round(itemPct)}%</span>
                        ) : (
                          <span className="text-zinc-600">Queued</span>
                        )}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <div className="space-y-1 text-[11px] font-mono text-[#d4d4d8] bg-[#121214] p-3 rounded border border-[#27272a] leading-relaxed">
            {(isUpload || isSmartSync || isCopy) && (progress.source_label || progress.source_path) && (
              <div className="flex items-baseline space-x-1 truncate">
                <span className="text-[#71717a] font-sans shrink-0">Source:</span>
                <span className="text-[#ededed] font-semibold truncate" title={progress.source_path || progress.source_label}>
                  {progress.source_label || progress.source_path}
                </span>
              </div>
            )}

            {progress.current_file && (
              <div className="flex items-baseline space-x-1 truncate">
                <span className="text-[#71717a] font-sans shrink-0">Name:</span>
                <span className="text-[#ededed] font-medium truncate" title={progress.current_file}>
                  {progress.current_file}
                </span>
              </div>
            )}

            {progress.detail && isSmartSync && (
              <div className="flex items-baseline space-x-1 truncate">
                <span className="text-[#71717a] font-sans shrink-0">Status:</span>
                <span className="text-[#4cc38a] font-medium truncate" title={progress.detail}>
                  {progress.detail}
                </span>
              </div>
            )}

            <div className="flex items-baseline space-x-1">
              <span className="text-[#71717a] font-sans shrink-0">Time remaining:</span>
              <span className="text-[#ededed] font-medium">{formatETA(progress.eta_seconds)}</span>
            </div>

            {progress.total !== undefined && (
              <div className="flex items-baseline space-x-1">
                <span className="text-[#71717a] font-sans shrink-0">Items remaining:</span>
                <span className="text-[#ededed] font-medium">
                  {itemsRemaining} {totalBytes > 0 ? `(${formatBytes(remainingBytes)})` : ''}
                </span>
              </div>
            )}
          </div>

          {isUpload && uploadQueue && uploadQueue.length > 0 && (
            <div className="space-y-1.5 bg-[#121214] border border-[#27272a] rounded p-2.5">
              <div className="flex items-center justify-between text-[10px] px-0.5">
                <span className="flex items-center space-x-1.5 font-semibold text-[#a78bfa] uppercase tracking-wider">
                  <FolderClock className="w-3 h-3" />
                  <span>Up Next ({uploadQueue.length} folder{uploadQueue.length === 1 ? '' : 's'})</span>
                </span>
                {onClearUploadQueue && (
                  <button
                    type="button"
                    onClick={onClearUploadQueue}
                    className="text-[#8e8e98] hover:text-[#e5484d] font-medium transition-colors cursor-pointer"
                  >
                    Clear
                  </button>
                )}
              </div>
              <div className="max-h-24 overflow-y-auto space-y-1 scrollbar-none">
                {uploadQueue.map((item, idx) => (
                  <div
                    key={item.id}
                    title={item.card_path}
                    className="flex items-center justify-between text-[11px] bg-[#0b0b0c] border border-[#27272a] rounded px-2 py-1 font-mono"
                  >
                    <div className="flex items-center space-x-2 min-w-0">
                      <span className="text-[10px] text-[#a78bfa] font-bold shrink-0">#{idx + 1}</span>
                      <span className="text-[#ededed] truncate">{item.label}</span>
                    </div>
                    <div className="flex items-center space-x-2 shrink-0 ml-2">
                      <span className="text-[10px] text-[#8e8e98]">{item.file_count}f</span>
                      {onRemoveQueuedUpload && (
                        <button
                          type="button"
                          onClick={() => onRemoveQueuedUpload(item.id)}
                          aria-label={`Remove ${item.label} from upload queue`}
                          className="text-[#8e8e98] hover:text-[#e5484d] transition-colors cursor-pointer"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Delete Progress Card */}
      {isDelete && (
        <div className="mt-3.5 space-y-2.5">
          <div className="p-3 bg-[#121214] border border-[#e5484d]/40 rounded space-y-1.5 text-xs font-mono">
            {progress.current_file && (
              <div className="flex items-center justify-between text-[#d4d4d8]">
                <span className="text-[#8e8e98]">Deleting:</span>
                <span className="text-[#e5484d] font-medium truncate max-w-[220px]" title={progress.current_file}>
                  {progress.current_file}
                </span>
              </div>
            )}

            {progress.total !== undefined && (
              <div className="flex items-center justify-between text-[#d4d4d8]">
                <span className="text-[#8e8e98]">Items remaining:</span>
                <span className="text-[#ededed] font-bold">
                  {itemsRemaining} of {progress.total}
                </span>
              </div>
            )}

            {progress.freed_bytes !== undefined && progress.freed_bytes > 0 && (
              <div className="flex items-center justify-between text-[#d4d4d8] pt-1 border-t border-[#27272a]">
                <span className="text-[#8e8e98]">Freed so far:</span>
                <span className="text-[#4cc38a] font-bold">
                  {formatBytes(progress.freed_bytes)}
                </span>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Generic Non-transfer Footer */}
      {!isTransfer && !isDelete && (
        <div className="flex items-center justify-between text-[11px] text-[#8e8e98] mt-2 font-mono">
          <span className="truncate mr-2">
            {progress.current !== undefined && progress.total !== undefined
              ? `${progress.current} / ${progress.total} items`
              : progress.detail || 'Processing...'}
          </span>
          <span className="text-[#ededed] font-bold shrink-0">{Math.round(currentPct)}%</span>
        </div>
      )}
    </div>
  );
});
ProgressCard.displayName = 'ProgressCard';

export const ProgressBar: React.FC<ProgressBarProps> = React.memo(({
  store,
  uploadQueue,
  onRemoveQueuedUpload,
  onClearUploadQueue,
}) => {
  const progressList = useLiveProgress(store);

  if (progressList.length === 0) return null;

  return (
    <div className="fixed bottom-6 right-6 z-40 flex flex-col gap-3 items-end pointer-events-none">
      {progressList.map((progress) => {
        const jobKey = progress.job_id || progress.type || progress.title;
        const cancellable =
          progress.type === 'copy' ||
          progress.type === 'upload_drive' ||
          progress.type === 'smart_sync';
        return (
          <ProgressCard
            key={jobKey}
            progress={progress}
            uploadQueue={progress.type === 'upload_drive' ? uploadQueue : undefined}
            onRemoveQueuedUpload={onRemoveQueuedUpload}
            onClearUploadQueue={onClearUploadQueue}
            onDismiss={() => store.dismiss(jobKey)}
            onCancel={
              cancellable && progress.type
                ? (mode) => store.cancel(progress.type!, mode, progress.job_id)
                : undefined
            }
          />
        );
      })}
    </div>
  );
});
ProgressBar.displayName = 'ProgressBar';
