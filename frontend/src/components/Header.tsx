import React from 'react';
import { Settings, Terminal } from 'lucide-react';

interface HeaderProps {
  onOpenSettings: () => void;
  onOpenLogs: () => void;
  logCount: number;
}

export const Header: React.FC<HeaderProps> = React.memo(({
  onOpenSettings,
  onOpenLogs,
  logCount,
}) => {
  return (
    <header className="border-b border-[#27272a] bg-[#0b0b0c] sticky top-0 z-30 px-6 py-2.5">
      <div className="max-w-7xl mx-auto flex items-center justify-between">
        <div className="flex items-center space-x-3">
          <h1 className="text-sm font-bold text-[#ededed] tracking-[0.14em] uppercase">
            CLEAN SYNC
          </h1>
          <span className="hidden sm:inline-block h-3.5 w-px bg-[#27272a]" aria-hidden="true" />
          <span className="hidden sm:inline-block text-[11px] font-mono text-[#71717a]">
            Dual-Backup Media Engine
          </span>
        </div>

        <div className="flex items-center space-x-2">
          <button
            type="button"
            onClick={onOpenLogs}
            className="flex items-center space-x-2 px-3 py-1.5 rounded bg-[#121214] border border-[#27272a] text-[#ededed] hover:bg-[#1c1c1f] hover:border-[#3f3f46] text-xs font-medium transition-colors cursor-pointer"
            title="View system activity logs"
          >
            <Terminal className="w-3.5 h-3.5 text-[#a1a1aa]" />
            <span>Logs</span>
            {logCount > 0 && (
              <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-semibold bg-[#1c1c1f] text-[#ededed] border border-[#3f3f46]">
                {logCount}
              </span>
            )}
          </button>

          <button
            type="button"
            onClick={onOpenSettings}
            title="Open Clean Sync configuration"
            className="flex items-center space-x-1.5 px-3 py-1.5 rounded bg-[#121214] border border-[#27272a] text-[#ededed] hover:bg-[#1c1c1f] hover:border-[#3f3f46] text-xs font-medium transition-colors cursor-pointer"
          >
            <Settings className="w-3.5 h-3.5 text-[#a1a1aa]" />
            <span>Settings</span>
          </button>
        </div>
      </div>
    </header>
  );
});
Header.displayName = 'Header';
