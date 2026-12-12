import React, { useEffect, useState } from 'react';
import { X, Terminal, RefreshCw, FileSpreadsheet, Download, FolderOpen } from 'lucide-react';
import type { LogItem, VerificationReceipt } from '../types';
import { formatBytes } from '../utils/formatters';

interface LogDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  logs: LogItem[];
  onRefresh: () => void | Promise<void>;
  receipts?: VerificationReceipt[];
  onRefreshReceipts?: () => void | Promise<void>;
  onDownloadReceipt?: (filename: string) => void | Promise<void>;
  onOpenReceiptsFolder?: () => void | Promise<void>;
}

export const LogDrawer: React.FC<LogDrawerProps> = React.memo(({
  isOpen,
  onClose,
  logs,
  onRefresh,
  receipts = [],
  onRefreshReceipts,
  onDownloadReceipt,
  onOpenReceiptsFolder,
}) => {
  const [activeTab, setActiveTab] = useState<'logs' | 'receipts'>('logs');
  const [isRefreshing, setIsRefreshing] = useState(false);

  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const handleRefreshClick = async () => {
    if (isRefreshing) return;
    setIsRefreshing(true);
    try {
      if (activeTab === 'receipts' && onRefreshReceipts) {
        await onRefreshReceipts();
      } else {
        await onRefresh();
      }
    } finally {
      setIsRefreshing(false);
    }
  };

  const getLevelColor = (level: string) => {
    switch (level.toUpperCase()) {
      case 'ERROR':
        return 'text-[#e5484d] bg-[#121214] border-[#e5484d]/40';
      case 'WARNING':
        return 'text-[#d9a036] bg-[#121214] border-[#d9a036]/40';
      case 'INFO':
      default:
        return 'text-[#4cc38a] bg-[#121214] border-[#27272a]';
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/75"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="activity-log-drawer-title"
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-lg h-full bg-[#0b0b0c] border-l border-[#27272a] flex flex-col animate-in slide-in-from-right duration-200"
      >
        <div className="p-4 border-b border-[#27272a] flex items-center justify-between bg-[#0b0b0c]">
          <div className="flex items-center space-x-2">
            <Terminal className="w-4 h-4 text-[#ededed]" />
            <h3 id="activity-log-drawer-title" className="text-sm font-semibold text-[#ededed] tracking-wide">
              Activity &amp; Verification Receipts
            </h3>
          </div>
          <div className="flex items-center space-x-2">
            <button
              type="button"
              onClick={() => void handleRefreshClick()}
              disabled={isRefreshing}
              aria-label="Refresh drawer"
              className="p-1.5 rounded text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] transition-colors cursor-pointer disabled:opacity-50"
              title="Refresh"
            >
              <RefreshCw className={`w-4 h-4 ${isRefreshing ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close activity log drawer"
              className="p-1.5 rounded text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] transition-colors cursor-pointer"
              title="Close"
            >
              <X className="w-4 h-3.5" />
            </button>
          </div>
        </div>

        {/* Clean APO Tab Switcher */}
        <div className="px-4 py-2 border-b border-[#27272a] bg-[#0b0b0c] flex items-center justify-between gap-2">
          <div className="inline-flex items-center bg-[#121214] border border-[#27272a] rounded p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setActiveTab('logs')}
              className={`px-3 py-1 rounded font-medium transition-colors cursor-pointer ${
                activeTab === 'logs'
                  ? 'bg-[#27272a] text-[#ededed]'
                  : 'text-[#8e8e98] hover:text-[#ededed]'
              }`}
            >
              Activity Log ({logs.length})
            </button>
            <button
              type="button"
              onClick={() => {
                setActiveTab('receipts');
                void onRefreshReceipts?.();
              }}
              className={`px-3 py-1 rounded font-medium transition-colors cursor-pointer flex items-center space-x-1.5 ${
                activeTab === 'receipts'
                  ? 'bg-[#27272a] text-[#ededed]'
                  : 'text-[#8e8e98] hover:text-[#ededed]'
              }`}
            >
              <FileSpreadsheet className="w-3.5 h-3.5 text-[#4cc38a]" />
              <span>Receipts ({receipts.length})</span>
            </button>
          </div>

          {activeTab === 'receipts' && onOpenReceiptsFolder && (
            <button
              type="button"
              onClick={() => void onOpenReceiptsFolder()}
              className="flex items-center space-x-1.5 px-2.5 py-1 rounded text-xs font-medium bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border border-[#27272a] hover:border-[#3f3f46] transition-colors cursor-pointer"
              title="Open CSV receipts folder in File Explorer"
            >
              <FolderOpen className="w-3.5 h-3.5 text-[#8e8e98]" />
              <span>Open Folder</span>
            </button>
          )}
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-2 font-mono text-[11px] bg-[#000000]">
          {activeTab === 'logs' ? (
            logs.length === 0 ? (
              <p className="text-[#71717a] text-center py-8">No log events recorded yet.</p>
            ) : (
              logs.map((log) => (
                <div key={log.id} className="p-2.5 rounded bg-[#0b0b0c] border border-[#27272a] space-y-1">
                  <div className="flex items-center justify-between">
                    <span className={`px-2 py-0.5 rounded text-[10px] font-bold border ${getLevelColor(log.level)}`}>
                      {log.level}
                    </span>
                    <span className="text-[#71717a] text-[10px]">{log.timestamp}</span>
                  </div>
                  <p className="text-[#ededed] break-words">{log.message}</p>
                  {log.details && (
                    <p className="text-[#8e8e98] text-[10px] break-all">{log.details}</p>
                  )}
                </div>
              ))
            )
          ) : receipts.length === 0 ? (
            <p className="text-[#71717a] text-center py-8 font-sans text-xs">
              No checksum verification receipts yet. Each offload, Smart Upload, or verified deletion generates a CSV manifest.
            </p>
          ) : (
            receipts.map((rec) => (
              <div key={rec.filename} className="p-3 rounded bg-[#0b0b0c] border border-[#27272a] space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="px-2 py-0.5 rounded text-[10px] font-semibold bg-[#121214] text-[#4cc38a] border border-[#27272a] uppercase shrink-0">
                      {rec.action || 'offload'}
                    </span>
                    <span className="text-[#ededed] font-semibold truncate" title={rec.source_label}>
                      {rec.source_label || 'Source'}
                    </span>
                  </div>
                  <span className="text-[#71717a] text-[10px] shrink-0">{rec.created_at}</span>
                </div>

                <div className="flex items-center justify-between gap-2 text-[10px] text-[#8e8e98]">
                  <span className="truncate" title={rec.filename}>
                    {rec.filename} • {rec.row_count} files ({formatBytes(rec.size_bytes)})
                  </span>
                  {onDownloadReceipt && (
                    <button
                      type="button"
                      onClick={() => void onDownloadReceipt(rec.filename)}
                      className="flex items-center space-x-1 px-2 py-1 rounded bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border border-[#27272a] hover:border-[#4cc38a] font-sans text-[11px] font-medium transition-colors cursor-pointer shrink-0"
                    >
                      <Download className="w-3 h-3 text-[#4cc38a]" />
                      <span>Download CSV</span>
                    </button>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
});
LogDrawer.displayName = 'LogDrawer';
