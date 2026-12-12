import React, { useRef, useState, useLayoutEffect, useEffect, useCallback } from 'react';
import { Search, X, LayoutGrid, List as ListIcon } from 'lucide-react';
import type { TabFilterCounts } from '../utils/fileFilters';

export interface FilterTabsProps {
  currentFilter: string;
  onFilterChange: (filter: string) => void;
  searchQuery: string;
  onSearchChange: (query: string) => void;
  selectedExt: string;
  onExtChange: (ext: string) => void;
  counts: TabFilterCounts;
  totalFiles: number;
  filteredCount: number;
  selectedCount: number;
  onClearSelection: () => void;
  viewMode: 'grid' | 'table';
  onViewModeChange: (mode: 'grid' | 'table') => void;
}

export const FilterTabs: React.FC<FilterTabsProps> = React.memo(({
  currentFilter,
  onFilterChange,
  searchQuery,
  onSearchChange,
  selectedExt,
  onExtChange,
  counts,
  totalFiles,
  filteredCount,
  selectedCount,
  onClearSelection,
  viewMode,
  onViewModeChange,
}) => {
  const tabs = [
    { id: 'ALL', label: 'All Files', count: counts.all },
    { id: 'NEW', label: 'Needs Offload', count: counts.newNeedsOffload, color: 'text-[#d9a036]' },
    { id: 'MISSING_CLOUD', label: 'Missing Cloud', count: counts.missingCloud, color: 'text-[#a78bfa]' },
    { id: 'MISSING_LOCAL', label: 'Missing Local', count: counts.missingLocal, color: 'text-[#60a5fa]' },
    { id: 'SAFE_TO_FORMAT', label: 'Safe to Format', count: counts.safeToFormat, color: 'text-[#4cc38a]' },
  ];

  const hiddenFilterBadge =
    currentFilter === 'LOCAL_ONLY'
      ? { label: 'Local Only', tone: 'bg-[#121214] text-[#60a5fa] border-[#60a5fa]/40' }
      : currentFilter === 'CLOUD_ONLY'
      ? { label: 'Cloud Only', tone: 'bg-[#121214] text-[#a78bfa] border-[#a78bfa]/40' }
      : null;

  const formatOptions = [
    { id: 'ALL', label: 'All' },
    { id: 'RAW', label: 'RAW' },
    { id: 'JPG', label: 'JPG' },
    { id: 'HEIF', label: 'HEIF' },
    { id: 'VIDEO', label: 'Video' },
    { id: 'AUDIO', label: 'Audio' },
  ];

  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [indicatorStyle, setIndicatorStyle] = useState<{ left: number; width: number }>({ left: 0, width: 0 });

  const updateIndicator = useCallback(() => {
    const activeEl = tabRefs.current[currentFilter];
    if (activeEl) {
      setIndicatorStyle({
        left: activeEl.offsetLeft,
        width: activeEl.offsetWidth,
      });
    } else {
      setIndicatorStyle((prev) => ({ ...prev, width: 0 }));
    }
  }, [currentFilter]);

  useLayoutEffect(() => {
    updateIndicator();
  }, [updateIndicator, counts]);

  useEffect(() => {
    window.addEventListener('resize', updateIndicator);
    return () => window.removeEventListener('resize', updateIndicator);
  }, [updateIndicator]);

  const formatRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [formatPill, setFormatPill] = useState<{ left: number; width: number }>({ left: 0, width: 0 });

  const updateFormatPill = useCallback(() => {
    const activeEl = formatRefs.current[selectedExt];
    if (activeEl) {
      setFormatPill({
        left: activeEl.offsetLeft,
        width: activeEl.offsetWidth,
      });
    }
  }, [selectedExt]);

  useLayoutEffect(() => {
    updateFormatPill();
  }, [updateFormatPill]);

  useEffect(() => {
    window.addEventListener('resize', updateFormatPill);
    return () => window.removeEventListener('resize', updateFormatPill);
  }, [updateFormatPill]);

  const viewRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [viewPill, setViewPill] = useState<{ left: number; width: number }>({ left: 0, width: 0 });

  const updateViewPill = useCallback(() => {
    const activeEl = viewRefs.current[viewMode];
    if (activeEl) {
      setViewPill({
        left: activeEl.offsetLeft,
        width: activeEl.offsetWidth,
      });
    }
  }, [viewMode]);

  useLayoutEffect(() => {
    updateViewPill();
  }, [updateViewPill]);

  useEffect(() => {
    window.addEventListener('resize', updateViewPill);
    return () => window.removeEventListener('resize', updateViewPill);
  }, [updateViewPill]);

  return (
    <div className="space-y-3">
      {/* Row 1: Horizontal Status Tabs */}
      <div className="relative border-b border-[#27272a] w-full">
        <div role="tablist" aria-label="Filter media files by backup status" className="grid grid-cols-5 w-full pb-0.5 relative">
          {tabs.map((tab) => {
            const isActive = currentFilter === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={isActive}
                ref={(el) => {
                  tabRefs.current[tab.id] = el;
                }}
                onClick={() => onFilterChange(tab.id)}
                className={`flex items-center justify-center space-x-1 sm:space-x-1.5 px-1 sm:px-2 py-2.5 text-xs tracking-wide transition-colors relative cursor-pointer min-w-0 ${
                  isActive ? 'text-[#ededed] font-semibold' : 'text-[#8e8e98] hover:text-[#ededed] font-medium'
                }`}
              >
                <span className="truncate">{tab.label}</span>
                <span
                  className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 transition-colors ${
                    isActive
                      ? 'bg-[#1c1c1f] text-[#ededed] border border-[#3f3f46]'
                      : 'bg-[#121214] text-[#71717a]'
                  } ${tab.color || ''}`}
                >
                  {tab.count}
                </span>
              </button>
            );
          })}

          <div
            className="absolute bottom-0 left-0 h-[2px] bg-[#ededed] pointer-events-none"
            style={{
              transform: `translateX(${indicatorStyle.left}px)`,
              width: `${indicatorStyle.width}px`,
              transition:
                'transform 240ms cubic-bezier(0.22, 1, 0.36, 1), width 240ms cubic-bezier(0.22, 1, 0.36, 1)',
            }}
          />
        </div>
      </div>

      {/* Row 2: Search Input */}
      <div className="relative w-full">
        <div className="w-full bg-[#121214] border border-[#27272a] focus-within:border-[#3f3f46] rounded px-3.5 py-2 flex items-center gap-3 transition-colors">
          <Search className="w-4 h-4 text-[#71717a] flex-shrink-0" aria-hidden="true" />
          <input
            type="text"
            aria-label="Search media files by filename, extension, or capture date"
            placeholder="Search by filename, extension, or capture date (e.g. DSCF9674, RAF, 2026-10-26)..."
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            className="w-full bg-transparent text-xs text-[#ededed] placeholder-[#71717a] focus:outline-none"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => onSearchChange('')}
              aria-label="Clear search query"
              className="p-1 text-[#8e8e98] hover:text-[#ededed] rounded hover:bg-[#1c1c1f] transition-colors cursor-pointer"
              title="Clear search"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Row 3: Segmented Format Selector, Clear Selection, Item Count, & View Switcher */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3 text-xs">
        <div className="flex items-center space-x-3">
          <div
            role="group"
            aria-label="Filter by media format"
            className="relative inline-flex items-center bg-[#0b0b0c] border border-[#27272a] rounded p-0.5 select-none"
          >
            <div
              className="absolute left-0 top-0.5 bottom-0.5 bg-[#27272a] border border-[#3f3f46] rounded pointer-events-none"
              style={{
                transform: `translateX(${formatPill.left}px)`,
                width: `${formatPill.width}px`,
                transition:
                  'transform 240ms cubic-bezier(0.22, 1, 0.36, 1), width 240ms cubic-bezier(0.22, 1, 0.36, 1)',
              }}
            />
            {formatOptions.map((opt) => {
              const isSelected = selectedExt === opt.id;
              return (
                <button
                  key={opt.id}
                  ref={(el) => {
                    formatRefs.current[opt.id] = el;
                  }}
                  type="button"
                  aria-pressed={isSelected}
                  onClick={() => onExtChange(opt.id)}
                  className={`relative z-10 px-3 py-1 text-xs font-semibold rounded transition-colors duration-150 cursor-pointer ${
                    isSelected ? 'text-[#ededed]' : 'text-[#8e8e98] hover:text-[#ededed]'
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          {hiddenFilterBadge && (
            <button
              type="button"
              onClick={() => onFilterChange('ALL')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-semibold border transition-colors cursor-pointer ${hiddenFilterBadge.tone}`}
              title={`Filtered by ${hiddenFilterBadge.label}. Click to show all files.`}
            >
              <span>{hiddenFilterBadge.label}</span>
              <X className="w-3 h-3" />
            </button>
          )}

          {selectedCount > 0 && (
            <button
              type="button"
              onClick={onClearSelection}
              className="px-2.5 py-1 rounded text-xs font-medium bg-[#121214] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#e5484d] text-[#8e8e98] hover:text-[#e5484d] transition-colors cursor-pointer"
              title="Clear selection"
            >
              Clear ({selectedCount})
            </button>
          )}
        </div>

        <div className="flex items-center justify-between sm:justify-end space-x-3">
          <span className="text-xs text-[#8e8e98] font-mono">
            Showing <strong className="text-[#ededed]">{filteredCount}</strong> of{' '}
            <strong className="text-[#ededed]">{totalFiles}</strong> files
            {selectedCount > 0 && (
              <span className="ml-1 text-[#60a5fa] font-semibold font-mono">
                ({selectedCount} selected)
              </span>
            )}
          </span>

          <div
            role="group"
            aria-label="View mode"
            className="relative inline-flex items-center bg-[#0b0b0c] border border-[#27272a] rounded p-0.5 select-none"
          >
            <div
              className="absolute left-0 top-0.5 bottom-0.5 bg-[#27272a] border border-[#3f3f46] rounded pointer-events-none"
              style={{
                transform: `translateX(${viewPill.left}px)`,
                width: `${viewPill.width}px`,
                transition:
                  'transform 240ms cubic-bezier(0.22, 1, 0.36, 1), width 240ms cubic-bezier(0.22, 1, 0.36, 1)',
              }}
            />
            <button
              ref={(el) => {
                viewRefs.current['grid'] = el;
              }}
              type="button"
              aria-label="Compact preview grid view"
              aria-pressed={viewMode === 'grid'}
              onClick={() => onViewModeChange('grid')}
              className={`relative z-10 p-1.5 rounded text-xs transition-colors duration-150 cursor-pointer ${
                viewMode === 'grid' ? 'text-[#ededed]' : 'text-[#8e8e98] hover:text-[#ededed]'
              }`}
              title="Compact Preview Grid"
            >
              <LayoutGrid className="w-3.5 h-3.5" />
            </button>
            <button
              ref={(el) => {
                viewRefs.current['table'] = el;
              }}
              type="button"
              aria-label="Detailed table view"
              aria-pressed={viewMode === 'table'}
              onClick={() => onViewModeChange('table')}
              className={`relative z-10 p-1.5 rounded text-xs transition-colors duration-150 cursor-pointer ${
                viewMode === 'table' ? 'text-[#ededed]' : 'text-[#8e8e98] hover:text-[#ededed]'
              }`}
              title="Table View"
            >
              <ListIcon className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
});
FilterTabs.displayName = 'FilterTabs';
