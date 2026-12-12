import React, { useEffect, useRef } from 'react';
import { AlertTriangle, Copy, HardDrive, X } from 'lucide-react';
import { formatBytes } from '../utils/formatters';

export interface PendingLowSpaceCopy {
  destinationPath: string;
  freeBytes: number;
  totalBytes: number;
  requiredBytes: number;
  totalFiles: number;
  canFitCount: number;
  canFitBytes: number;
  overrideFiles?: string[];
}

interface LowSpaceConfirmModalProps {
  pending: PendingLowSpaceCopy | null;
  onClose: () => void;
  onConfirmCopyUntilFull: () => void;
  isCopying: boolean;
}

export const LowSpaceConfirmModal: React.FC<LowSpaceConfirmModalProps> = ({
  pending,
  onClose,
  onConfirmCopyUntilFull,
  isCopying,
}) => {
  const submittingRef = useRef(false);
  const isCopyingRef = useRef(isCopying);

  useEffect(() => {
    submittingRef.current = false;
  }, [pending]);

  useEffect(() => {
    isCopyingRef.current = isCopying;
    if (!isCopying) {
      submittingRef.current = false;
    }
  }, [isCopying]);

  useEffect(() => {
    if (!pending) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isCopying) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isCopying, onClose, pending]);

  if (!pending) return null;

  const safeRequired = Number.isFinite(pending.requiredBytes) && pending.requiredBytes > 0 ? pending.requiredBytes : 0;
  const safeFree = Number.isFinite(pending.freeBytes) && pending.freeBytes > 0 ? pending.freeBytes : 0;
  const shortfallBytes = Math.max(0, safeRequired - safeFree);
  const driveIsCompletelyFull = pending.canFitCount === 0;

  const handleConfirmClick = () => {
    if (isCopyingRef.current || submittingRef.current) return;
    submittingRef.current = true;
    onConfirmCopyUntilFull();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 animate-in fade-in duration-150"
      onClick={() => {
        if (!isCopying) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="low-space-confirm-modal-title"
        onClick={(e) => e.stopPropagation()}
        className="bg-[#0b0b0c] border border-[#27272a] rounded max-w-lg w-full overflow-hidden flex flex-col"
      >
        {/* Header */}
        <div className="px-5 py-3.5 border-b border-[#27272a] flex items-center justify-between bg-[#0b0b0c]">
          <div className="flex items-center space-x-2.5 text-[#d9a036]">
            <div className="p-2 rounded bg-[#121214] border border-[#27272a]">
              <AlertTriangle className="w-4 h-4 text-[#d9a036]" />
            </div>
            <div>
              <h2 id="low-space-confirm-modal-title" className="font-semibold text-sm text-[#ededed] leading-tight">
                {driveIsCompletelyFull ? 'Destination Drive Is Full' : 'Not Enough Space on Local Drive'}
              </h2>
              <p className="text-xs text-[#8e8e98]">
                This copy will not be able to finish all selected files.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={isCopying}
            onClick={onClose}
            aria-label="Close low space confirmation modal"
            className="text-[#8e8e98] hover:text-[#ededed] p-1.5 rounded hover:bg-[#1c1c1f] transition-colors cursor-pointer disabled:opacity-40"
            title="Cancel"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-5 space-y-4">
          <div className="flex items-center space-x-2 px-3 py-2 rounded bg-[#121214] border border-[#27272a] text-xs font-mono text-[#ededed]">
            <HardDrive className="w-4 h-4 text-[#d9a036] shrink-0" />
            <span className="truncate" title={pending.destinationPath}>
              {pending.destinationPath}
            </span>
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div className="bg-[#121214] border border-[#27272a] rounded p-3">
              <div className="text-[10px] text-[#8e8e98] uppercase tracking-wider font-semibold">
                Needed ({pending.totalFiles})
              </div>
              <div className="text-sm font-bold text-[#ededed] mt-0.5 font-mono">
                {formatBytes(safeRequired)}
              </div>
            </div>
            <div className="bg-[#121214] border border-[#27272a] rounded p-3">
              <div className="text-[10px] text-[#8e8e98] uppercase tracking-wider font-semibold">
                Free Space
              </div>
              <div className="text-sm font-bold text-[#d9a036] mt-0.5 font-mono">
                {formatBytes(safeFree)}
              </div>
            </div>
            <div className="bg-[#121214] border border-[#e5484d]/40 rounded p-3">
              <div className="text-[10px] text-[#e5484d] uppercase tracking-wider font-semibold">
                Shortfall
              </div>
              <div className="text-sm font-bold text-[#e5484d] mt-0.5 font-mono">
                {formatBytes(shortfallBytes)}
              </div>
            </div>
          </div>

          {driveIsCompletelyFull ? (
            <div className="p-3.5 rounded bg-[#121214] border border-[#27272a] text-xs text-[#ededed] leading-relaxed space-y-1.5">
              <p>
                None of the <strong>{pending.totalFiles}</strong> file
                {pending.totalFiles === 1 ? '' : 's'} can fit in the remaining{' '}
                <strong className="text-[#d9a036]">{formatBytes(safeFree)}</strong>.
              </p>
              <p className="text-[#8e8e98]">
                Free up space, enable <strong className="text-[#ededed]">Rolling Cloud Cache Mode</strong> in Settings to automatically evict cloud-verified local files, or pick another local folder.
              </p>
            </div>
          ) : (
            <div className="p-3.5 rounded bg-[#121214] border border-[#27272a] text-xs text-[#ededed] leading-relaxed space-y-1.5">
              <p>
                About <strong>{pending.canFitCount} of {pending.totalFiles}</strong> file
                {pending.totalFiles === 1 ? '' : 's'} ({formatBytes(pending.canFitBytes)}) can still be copied before the drive fills up.
              </p>
              <p className="text-[#8e8e98]">
                Enable <strong className="text-[#ededed]">Rolling Cloud Cache Mode</strong> in Settings or Smart Upload to automatically reclaim space from files verified in Google Drive.
              </p>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-5 py-3.5 border-t border-[#27272a] bg-[#0b0b0c] flex items-center justify-end space-x-2.5">
          <button
            type="button"
            disabled={isCopying}
            onClick={onClose}
            className="px-3.5 py-2 rounded text-xs font-medium text-[#ededed] bg-[#121214] hover:bg-[#1c1c1f] border border-[#27272a] transition-colors cursor-pointer disabled:opacity-40"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={isCopying}
            onClick={handleConfirmClick}
            className="flex items-center space-x-2 px-4 py-2 rounded text-xs font-semibold text-[#0b0b0c] bg-[#ededed] hover:bg-white border border-[#ededed] transition-colors cursor-pointer disabled:opacity-40"
          >
            <Copy className="w-3.5 h-3.5" />
            <span>{driveIsCompletelyFull ? 'Copy Anyway' : 'Copy Until Full'}</span>
          </button>
        </div>
      </div>
    </div>
  );
};
