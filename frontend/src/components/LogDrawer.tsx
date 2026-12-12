import React, { useEffect, useState } from 'react';
import { X, Terminal, RefreshCw } from 'lucide-react';
import type { LogItem } from '../types';

interface LogDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  logs: LogItem[];
  onRefresh: () => void | Promise<void>;
}

export const LogDrawer: React.FC<LogDrawerProps> = React.memo(({
  isOpen,
  onClose,
  logs,
  onRefresh,
}) => {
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
      await onRefresh();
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
              System Activity Log
            </h3>
          </div>
          <div className="flex items-center space-x-2">
            <button
              type="button"
              onClick={() => void handleRefreshClick()}
              disabled={isRefreshing}
              aria-label="Refresh system activity logs"
              className="p-1.5 rounded text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] transition-colors cursor-pointer disabled:opacity-50"
              title="Refresh logs"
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

        <div className="flex-1 overflow-y-auto p-4 space-y-2 font-mono text-[11px] bg-[#000000]">
          {logs.length === 0 ? (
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
          )}
        </div>
      </div>
    </div>
  );
});
LogDrawer.displayName = 'LogDrawer';
