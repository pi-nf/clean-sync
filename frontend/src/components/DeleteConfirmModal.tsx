import React, { useState, useEffect, useMemo, useRef } from 'react';
import { AlertTriangle, Trash2, X, ShieldCheck, Sliders, HardDrive, Cloud } from 'lucide-react';
import type { FrozenDeleteSnapshot } from '../types';
import { formatBytes, formatMatchingModeLabel } from '../utils/formatters';
import { useLiveProgress, type ProgressStore } from '../hooks/useCardData';

interface DeleteConfirmModalProps {
  snapshot: FrozenDeleteSnapshot | null;
  onClose: () => void;
  onConfirmDelete: (snapshot: FrozenDeleteSnapshot, allowCloudOnly: boolean) => Promise<void>;
  isDeleting: boolean;
  progressStore: ProgressStore;
}

export const DeleteConfirmModal: React.FC<DeleteConfirmModalProps> = ({
  snapshot,
  onClose,
  onConfirmDelete,
  isDeleting,
  progressStore,
}) => {
  const progressList = useLiveProgress(progressStore);
  const deleteProgress = progressList.find((p) => p.type === 'delete');

  const currentSnapshotId = snapshot?.snapshotId ?? -1;
  const [confirmations, setConfirmations] = useState<{
    snapshotId: number;
    filenameOnly: boolean;
    localOnly: boolean;
    cloudOnly: boolean;
  }>({
    snapshotId: currentSnapshotId,
    filenameOnly: false,
    localOnly: false,
    cloudOnly: false,
  });

  const confirmFilenameOnly =
    confirmations.snapshotId === currentSnapshotId && confirmations.filenameOnly;
  const confirmLocalOnly =
    confirmations.snapshotId === currentSnapshotId && confirmations.localOnly;
  const confirmCloudOnly =
    confirmations.snapshotId === currentSnapshotId && confirmations.cloudOnly;

  const submittingRef = useRef(false);
  const isDeletingRef = useRef(isDeleting);

  useEffect(() => {
    submittingRef.current = false;
  }, [snapshot?.snapshotId]);

  useEffect(() => {
    isDeletingRef.current = isDeleting;
    if (!isDeleting) {
      submittingRef.current = false;
    }
  }, [isDeleting]);

  // Escape-to-close support
  useEffect(() => {
    if (!snapshot || snapshot.files.length === 0) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isDeleting) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [snapshot, isDeleting, onClose]);

  const summary = useMemo(() => {
    if (!snapshot) {
      return {
        totalBytes: 0,
        dualCopyCount: 0,
        localOnlyCount: 0,
        cloudOnlyCount: 0,
        unbackedUpCount: 0,
      };
    }
    let totalBytes = 0;
    let dualCopyCount = 0;
    let localOnlyCount = 0;
    let cloudOnlyCount = 0;
    let unbackedUpCount = 0;

    for (const f of snapshot.files) {
      const fileSize = Number.isFinite(f.file_size) && f.file_size > 0 ? f.file_size : 0;
      totalBytes += fileSize;
      const hasLocal = f.local_status === 'MATCHED';
      const hasCloud = f.gdrive_status === 'MATCHED';
      if (f.overall_status === 'FULLY_BACKED_UP' && hasLocal && hasCloud) {
        dualCopyCount += 1;
      } else if (f.overall_status === 'LOCAL_ONLY' && hasLocal) {
        localOnlyCount += 1;
      } else if (f.overall_status === 'CLOUD_ONLY' && hasCloud) {
        cloudOnlyCount += 1;
      } else if (hasLocal && hasCloud) {
        dualCopyCount += 1;
      } else if (hasLocal) {
        localOnlyCount += 1;
      } else if (hasCloud) {
        cloudOnlyCount += 1;
      } else {
        unbackedUpCount += 1;
      }
    }
    return { totalBytes, dualCopyCount, localOnlyCount, cloudOnlyCount, unbackedUpCount };
  }, [snapshot]);

  if (!snapshot || snapshot.files.length === 0) return null;

  const isLocalFolder = snapshot.sourceMode === 'staging';
  const isFilenameOnlyMode = snapshot.matchingStrictness === 'filename_only';
  const hasLocalOnly = summary.localOnlyCount > 0;
  const hasCloudOnly = summary.cloudOnlyCount > 0;
  const hasUnbackedUp = summary.unbackedUpCount > 0;
  const isStrictlyCloudOnly =
    !hasUnbackedUp && hasCloudOnly && summary.dualCopyCount === 0 && summary.localOnlyCount === 0;
  const isStrictlyLocalOnly =
    !hasUnbackedUp && hasLocalOnly && summary.dualCopyCount === 0 && summary.cloudOnlyCount === 0;

  const canConfirm =
    !isDeleting &&
    !hasUnbackedUp &&
    (!isFilenameOnlyMode || confirmFilenameOnly) &&
    (!hasLocalOnly || confirmLocalOnly) &&
    (!hasCloudOnly || confirmCloudOnly);

  const rawDeletePct =
    deleteProgress && Number.isFinite(deleteProgress.percent) ? deleteProgress.percent : 0;
  const deleteProgressPct = Math.min(100, Math.max(0, rawDeletePct));

  const handleConfirmClick = async () => {
    if (!canConfirm || submittingRef.current) return;
    submittingRef.current = true;
    try {
      await onConfirmDelete(snapshot, hasCloudOnly && confirmCloudOnly);
    } finally {
      if (!isDeletingRef.current) {
        submittingRef.current = false;
      }
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 animate-in fade-in duration-150"
      onClick={() => {
        if (!isDeleting) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="delete-confirm-modal-title"
        onClick={(e) => e.stopPropagation()}
        className="bg-[#0b0b0c] border border-[#e5484d]/50 rounded max-w-lg w-full overflow-hidden flex flex-col max-h-[88vh]"
      >
        {/* Header */}
        <div className="px-5 py-3.5 border-b border-[#27272a] flex items-center justify-between bg-[#0b0b0c]">
          <div className="flex items-center space-x-2.5 text-[#e5484d]">
            <div className="p-2 rounded bg-[#121214] border border-[#27272a]">
              <Trash2 className="w-4 h-4 text-[#e5484d]" />
            </div>
            <div>
              <h3 id="delete-confirm-modal-title" className="text-sm font-semibold text-[#ededed] tracking-wide">
                {isStrictlyCloudOnly
                  ? isLocalFolder
                    ? 'Delete Cloud-Only Files from Local Folder?'
                    : 'Delete Cloud-Only Files from External Source?'
                  : isStrictlyLocalOnly
                  ? isLocalFolder
                    ? 'Delete Local-Only Files from Local Folder?'
                    : 'Delete Local-Only Files from External Source?'
                  : isLocalFolder
                  ? 'Delete Backed-Up Files from Local Folder?'
                  : 'Delete Backed-Up Files from External Source?'}
              </h3>
              <p className="text-[11px] text-[#8e8e98]">
                {isLocalFolder ? 'Local folder:' : 'External drive:'}{' '}
                <span className="font-mono text-[#ededed]">{snapshot.cardPath}</span>
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isDeleting}
            aria-label="Close delete confirmation modal"
            className="text-[#8e8e98] hover:text-[#ededed] p-1 rounded hover:bg-[#1c1c1f] transition-colors disabled:opacity-40 cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-5 space-y-3 overflow-y-auto">
          {/* Matching Mode & Backup Copy Breakdown */}
          <div className="p-3 bg-[#121214] border border-[#27272a] rounded space-y-2.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-[#8e8e98] flex items-center space-x-1.5">
                <Sliders className="w-3.5 h-3.5 text-[#ededed]" />
                <span>Active Scan Matching Mode:</span>
              </span>
              <span
                className={`px-2 py-0.5 rounded font-mono text-[11px] font-bold border ${
                  isFilenameOnlyMode
                    ? 'bg-[#1c1c1f] text-[#d9a036] border-[#d9a036]/40'
                    : 'bg-[#1c1c1f] text-[#ededed] border-[#3f3f46]'
                }`}
              >
                {formatMatchingModeLabel(snapshot.matchingStrictness)}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2 pt-1.5 border-t border-[#27272a] text-[11px]">
              <div className="p-2 rounded bg-[#0b0b0c] border border-[#27272a] text-center">
                <div className="font-mono font-bold text-[#4cc38a] text-sm">{summary.dualCopyCount}</div>
                <div className="text-[#8e8e98] text-[10px]">Local + Cloud</div>
              </div>
              <div className="p-2 rounded bg-[#0b0b0c] border border-[#27272a] text-center">
                <div className="font-mono font-bold text-[#60a5fa] text-sm">{summary.localOnlyCount}</div>
                <div className="text-[#8e8e98] text-[10px]">Local Only (1x)</div>
              </div>
              <div className="p-2 rounded bg-[#0b0b0c] border border-[#27272a] text-center">
                <div className="font-mono font-bold text-[#a78bfa] text-sm">{summary.cloudOnlyCount}</div>
                <div className="text-[#8e8e98] text-[10px]">Cloud Only (1x)</div>
              </div>
            </div>
          </div>

          {/* Safety Verification Summary */}
          <div className="p-3 bg-[#121214] border border-[#4cc38a]/40 rounded text-[#ededed] text-xs flex items-start space-x-2.5">
            <ShieldCheck className="w-4 h-4 text-[#4cc38a] shrink-0 mt-0.5" />
            <div className="leading-relaxed text-[#d4d4d8]">
              <strong className="text-[#4cc38a] block mb-0.5">Live Cryptographic Verification + Preview Cleanup:</strong>
              Before deleting any file from {isLocalFolder ? 'this local folder' : 'the external source'}, the backend verifies exact byte size and MD5 checksum against the backup copy. Paired DJI low-res previews (<span className="font-mono">.LRF/.LRV/.THM/.SCR</span>) are also cleaned automatically when enabled. Freeing{' '}
              <strong className="text-[#ededed]">{formatBytes(summary.totalBytes)}</strong> across{' '}
              <strong className="text-[#ededed]">{snapshot.files.length} frozen target file{snapshot.files.length === 1 ? '' : 's'}</strong>.
            </div>
          </div>

          {/* Explicit Confirmation 1: Filename-Only Mode Warning */}
          {isFilenameOnlyMode && (
            <label className="p-3 bg-[#121214] border border-[#d9a036]/40 rounded text-[#ededed] text-xs flex items-start space-x-2.5 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={confirmFilenameOnly}
                disabled={isDeleting}
                onChange={(e) =>
                  setConfirmations((prev) => ({
                    snapshotId: currentSnapshotId,
                    filenameOnly: e.target.checked,
                    localOnly: prev.snapshotId === currentSnapshotId ? prev.localOnly : false,
                    cloudOnly: prev.snapshotId === currentSnapshotId ? prev.cloudOnly : false,
                  }))
                }
                className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#d9a036] shrink-0 cursor-pointer"
              />
              <span className="leading-relaxed text-[#d4d4d8]">
                <strong className="text-[#d9a036] block">Confirm Filename-Only Mode:</strong>
                Current scan used <em>Filename Only</em> matching. I confirm proceeding with deletion (any file whose live size + MD5 differs from backup will be safely blocked).
              </span>
            </label>
          )}

          {/* Explicit Confirmation 2: Single-Copy Local-Only Warning */}
          {hasLocalOnly && (
            <label className="p-3 bg-[#121214] border border-[#60a5fa]/40 rounded text-[#ededed] text-xs flex items-start space-x-2.5 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={confirmLocalOnly}
                disabled={isDeleting}
                onChange={(e) =>
                  setConfirmations((prev) => ({
                    snapshotId: currentSnapshotId,
                    filenameOnly: prev.snapshotId === currentSnapshotId ? prev.filenameOnly : false,
                    localOnly: e.target.checked,
                    cloudOnly: prev.snapshotId === currentSnapshotId ? prev.cloudOnly : false,
                  }))
                }
                className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#60a5fa] shrink-0 cursor-pointer"
              />
              <span className="leading-relaxed text-[#d4d4d8]">
                <strong className="text-[#60a5fa] flex items-center gap-1">
                  <HardDrive className="w-3.5 h-3.5" />
                  <span>Confirm {summary.localOnlyCount} Single-Copy Local File{summary.localOnlyCount === 1 ? '' : 's'}:</span>
                </strong>
                {summary.localOnlyCount} selected file{summary.localOnlyCount === 1 ? ' is' : 's are'} backed up on Local Disk only (not uploaded to Google Drive).
              </span>
            </label>
          )}

          {/* Explicit Confirmation 3: Single-Copy Cloud-Only Warning */}
          {hasCloudOnly && (
            <label className="p-3 bg-[#121214] border border-[#a78bfa]/40 rounded text-[#ededed] text-xs flex items-start space-x-2.5 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={confirmCloudOnly}
                disabled={isDeleting}
                onChange={(e) =>
                  setConfirmations((prev) => ({
                    snapshotId: currentSnapshotId,
                    filenameOnly: prev.snapshotId === currentSnapshotId ? prev.filenameOnly : false,
                    localOnly: prev.snapshotId === currentSnapshotId ? prev.localOnly : false,
                    cloudOnly: e.target.checked,
                  }))
                }
                className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#a78bfa] shrink-0 cursor-pointer"
              />
              <span className="leading-relaxed text-[#d4d4d8]">
                <strong className="text-[#a78bfa] flex items-center gap-1">
                  <Cloud className="w-3.5 h-3.5" />
                  <span>Allow {summary.cloudOnlyCount} Cloud-Only Single-Copy Deletion{summary.cloudOnlyCount === 1 ? '' : 's'}:</span>
                </strong>
                {summary.cloudOnlyCount} selected file{summary.cloudOnlyCount === 1 ? ' has' : 's have'} no local disk copy and will be live-verified against Google Drive MD5 before removal.
              </span>
            </label>
          )}

          {/* Blocked Unbacked-Up Files Guard */}
          {hasUnbackedUp && (
            <div className="p-3 bg-[#121214] border border-[#e5484d] rounded text-[#ededed] text-xs flex items-start space-x-2.5">
              <AlertTriangle className="w-4 h-4 text-[#e5484d] shrink-0 mt-0.5" />
              <span className="leading-relaxed text-[#d4d4d8]">
                <strong className="text-[#e5484d] block">Deletion Blocked — Unbacked-Up Files Detected:</strong>
                {summary.unbackedUpCount} file{summary.unbackedUpCount === 1 ? ' is' : 's are'} neither copied locally nor uploaded to Google Drive. Delete is disabled until every target file has a verified backup.
              </span>
            </div>
          )}

          <div className="p-3 bg-[#121214] border border-[#27272a] rounded text-[#8e8e98] text-xs flex items-center space-x-2">
            <AlertTriangle className="w-4 h-4 text-[#e5484d] shrink-0" />
            <span>
              This permanently removes verified files from {isLocalFolder ? 'this local folder' : 'the external source'} while keeping your backup destination(s) intact.
            </span>
          </div>

          {/* Active Deletion Progress Bar */}
          {isDeleting && (
            <div className="p-3.5 bg-[#121214] border border-[#e5484d]/40 rounded space-y-2 animate-in fade-in duration-150">
              <div className="flex items-center justify-between text-xs">
                <span className="text-[#ededed] font-medium flex items-center space-x-2">
                  <span className="w-2 h-2 rounded-full bg-[#e5484d] animate-pulse" />
                  <span>
                    {isLocalFolder
                      ? 'Verifying & Deleting Files from Folder...'
                      : 'Verifying & Deleting Files from Source...'}
                  </span>
                </span>
                <span className="font-mono text-[#e5484d] font-bold">
                  {Math.round(deleteProgressPct)}%
                </span>
              </div>
              <div className="w-full bg-[#000000] rounded h-2 overflow-hidden border border-[#27272a]">
                <div
                  className="bg-[#e5484d] h-full transition-all duration-200"
                  style={{ width: `${Math.max(5, deleteProgressPct)}%` }}
                />
              </div>
              <div className="flex items-center justify-between text-[11px] font-mono text-[#8e8e98]">
                <span className="truncate max-w-[260px]">
                  {deleteProgress?.current_file
                    ? deleteProgress.current_file
                    : 'Verifying MD5 checksums...'}
                </span>
                {deleteProgress?.total !== undefined && (
                  <span className="shrink-0 text-[#ededed]">
                    {deleteProgress.current || 0} of {deleteProgress.total}
                  </span>
                )}
              </div>
            </div>
          )}

          {/* Frozen Files List Preview */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-xs text-[#8e8e98] font-medium px-1">
              <span>Frozen target list ({snapshot.files.length}):</span>
              <span className="font-mono text-[#ededed]">{formatBytes(summary.totalBytes)} total</span>
            </div>
            <div className="max-h-44 overflow-y-auto space-y-1 p-2 bg-[#000000] border border-[#27272a] rounded font-mono text-xs divide-y divide-[#18181b]">
              {snapshot.files.map((f) => (
                <div
                  key={f.id !== undefined ? `${f.id}:${f.rel_path}` : f.rel_path}
                  className="flex items-center justify-between py-1.5 px-2 text-[#d4d4d8]"
                >
                  <div className="truncate flex-1 mr-2" title={f.rel_path}>
                    <span className="text-[#ededed]">{f.filename}</span>
                    {f.local_path ? (
                      <span className="block text-[10px] text-[#71717a] truncate" title={f.local_path}>
                        Local: {f.local_path}
                      </span>
                    ) : f.gdrive_status === 'MATCHED' ? (
                      <span className="block text-[10px] text-[#a78bfa] truncate">
                        Cloud Only: Google Drive {f.gdrive_id ? `(${f.gdrive_id})` : ''}
                      </span>
                    ) : null}
                  </div>
                  <span className="text-[#8e8e98] text-[11px] shrink-0">{formatBytes(f.file_size)}</span>
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="px-5 py-3.5 border-t border-[#27272a] bg-[#0b0b0c] flex items-center justify-between">
          <span className="text-xs text-[#8e8e98]">
            Freed storage: <strong className="text-[#ededed] font-mono">{formatBytes(summary.totalBytes)}</strong>
          </span>
          <div className="flex items-center space-x-2.5">
            <button
              type="button"
              onClick={onClose}
              disabled={isDeleting}
              className="px-3.5 py-2 rounded text-xs font-medium text-[#ededed] bg-[#121214] hover:bg-[#1c1c1f] border border-[#27272a] transition-colors disabled:opacity-40 cursor-pointer"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => void handleConfirmClick()}
              disabled={!canConfirm}
              className="flex items-center space-x-1.5 px-4 py-2 rounded text-xs font-semibold bg-[#e5484d] hover:bg-[#dc3b40] text-white border border-[#e5484d] transition-colors disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span>
                {isDeleting
                  ? 'Deleting...'
                  : isStrictlyCloudOnly
                  ? `Delete Cloud-Only (${snapshot.files.length})`
                  : isStrictlyLocalOnly
                  ? `Delete Local-Only (${snapshot.files.length})`
                  : `${isLocalFolder ? 'Delete from Folder' : 'Delete from Source'} (${snapshot.files.length})`}
              </span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
