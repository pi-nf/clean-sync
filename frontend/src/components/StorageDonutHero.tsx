import React, { useState, useMemo, useEffect, useRef } from 'react';
import { AlertCircle, FolderPlus, Settings as SettingsIcon, RefreshCw } from 'lucide-react';
import type { DriveInfo, SourceMode, SummaryStats } from '../types';
import { formatBytes } from '../utils/formatters';

function isSubfolderPath(path: string): boolean {
  const trimmed = path.trim();
  if (!trimmed) return false;
  if (/^[a-zA-Z]:/.test(trimmed)) {
    return !/^[a-zA-Z]:[\\/]?$/.test(trimmed);
  }
  if (/^\/(Volumes|media|mnt)\/[^/]+\/?$/i.test(trimmed)) {
    return false;
  }
  return trimmed !== '/';
}

function finiteNonNeg(val?: number | null): number {
  return typeof val === 'number' && Number.isFinite(val) && val > 0 ? val : 0;
}

const CANONICAL_SLICE_IDS = [
  'fully_backed_up',
  'local_only',
  'cloud_only',
  'new_count',
  'other_system',
  'free_space',
] as const;

type CanonicalSliceId = (typeof CANONICAL_SLICE_IDS)[number];
type FractionMap = Record<CanonicalSliceId, number>;

const ANIMATION_DURATION_MS = 520;

function zeroFractions(): FractionMap {
  return {
    fully_backed_up: 0,
    local_only: 0,
    cloud_only: 0,
    new_count: 0,
    other_system: 0,
    free_space: 0,
  };
}

function easeOutCubic(t: number): number {
  const clamped = Math.min(1, Math.max(0, t));
  return 1 - Math.pow(1 - clamped, 3);
}

interface StorageDonutHeroProps {
  cardPath: string;
  isMounted: boolean;
  driveInfo: DriveInfo | null;
  stats: SummaryStats;
  sourceMode?: SourceMode;
  selectedFilter?: string;
  onSelectFilter: (filter: string) => void;
  onOpenSettings: () => void;
  onGenerateMock: () => void;
  embedded?: boolean;
  onScanCard?: () => void;
  isScanning?: boolean;
  isBusy?: boolean;
}

interface DonutSlice {
  id: string;
  filterId: string;
  label: string;
  bytes: number;
  files?: number;
  color: string;
  glowColor: string;
  dotColor: string;
  startAngle: number;
  endAngle: number;
  percentage: number;
  isMedia: boolean;
}

interface LabelPosition {
  slice: DonutSlice;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  x2: number;
  isRight: boolean;
}

function polarToCartesian(centerX: number, centerY: number, radius: number, angleInDegrees: number) {
  const angleInRadians = ((angleInDegrees - 90) * Math.PI) / 180.0;
  return {
    x: centerX + radius * Math.cos(angleInRadians),
    y: centerY + radius * Math.sin(angleInRadians),
  };
}

function describeDonutSlice(
  cx: number,
  cy: number,
  innerR: number,
  outerR: number,
  startAngle: number,
  endAngle: number
) {
  const rawSweep = Math.max(endAngle - startAngle, 0.01);
  if (rawSweep >= 359.9) {
    const topOuter = polarToCartesian(cx, cy, outerR, startAngle);
    const botOuter = polarToCartesian(cx, cy, outerR, startAngle + 180);
    const topInner = polarToCartesian(cx, cy, innerR, startAngle);
    const botInner = polarToCartesian(cx, cy, innerR, startAngle + 180);
    if (Number.isNaN(topOuter.x) || Number.isNaN(botOuter.x)) return '';
    return [
      `M ${topOuter.x.toFixed(2)} ${topOuter.y.toFixed(2)}`,
      `A ${outerR} ${outerR} 0 1 1 ${botOuter.x.toFixed(2)} ${botOuter.y.toFixed(2)}`,
      `A ${outerR} ${outerR} 0 1 1 ${topOuter.x.toFixed(2)} ${topOuter.y.toFixed(2)}`,
      'Z',
      `M ${topInner.x.toFixed(2)} ${topInner.y.toFixed(2)}`,
      `A ${innerR} ${innerR} 0 1 0 ${botInner.x.toFixed(2)} ${botInner.y.toFixed(2)}`,
      `A ${innerR} ${innerR} 0 1 0 ${topInner.x.toFixed(2)} ${topInner.y.toFixed(2)}`,
      'Z',
    ].join(' ');
  }

  const sweep = Math.min(rawSweep, 359.89);
  const effectiveEnd = startAngle + sweep;

  const startOuter = polarToCartesian(cx, cy, outerR, startAngle);
  const endOuter = polarToCartesian(cx, cy, outerR, effectiveEnd);
  const startInner = polarToCartesian(cx, cy, innerR, effectiveEnd);
  const endInner = polarToCartesian(cx, cy, innerR, startAngle);

  if (Number.isNaN(startOuter.x) || Number.isNaN(endOuter.x)) return '';

  const largeArcFlag = sweep <= 180 ? 0 : 1;

  return [
    `M ${startOuter.x.toFixed(2)} ${startOuter.y.toFixed(2)}`,
    `A ${outerR} ${outerR} 0 ${largeArcFlag} 1 ${endOuter.x.toFixed(2)} ${endOuter.y.toFixed(2)}`,
    `L ${startInner.x.toFixed(2)} ${startInner.y.toFixed(2)}`,
    `A ${innerR} ${innerR} 0 ${largeArcFlag} 0 ${endInner.x.toFixed(2)} ${endInner.y.toFixed(2)}`,
    'Z',
  ].join(' ');
}

export const StorageDonutHero: React.FC<StorageDonutHeroProps> = React.memo(({
  cardPath,
  isMounted,
  driveInfo,
  stats,
  sourceMode = 'card',
  selectedFilter,
  onSelectFilter,
  onOpenSettings,
  onGenerateMock,
  embedded = false,
  onScanCard,
  isScanning = false,
  isBusy = false,
}) => {
  const [hoveredSliceId, setHoveredSliceId] = useState<string | null>(null);

  const isMockCard = cardPath.toLowerCase().includes('mock_data');
  const isFolderSource =
    sourceMode === 'staging' ||
    (!isMockCard && !driveInfo?.is_removable && isSubfolderPath(cardPath));

  const fullyBackedUpBytes = finiteNonNeg(stats.fully_backed_up_bytes);
  const localOnlyBytes = finiteNonNeg(stats.local_only_bytes);
  const cloudOnlyBytes = finiteNonNeg(stats.cloud_only_bytes);
  const newBytes = finiteNonNeg(stats.new_bytes);

  const totalMediaBytes = fullyBackedUpBytes + localOnlyBytes + cloudOnlyBytes + newBytes;

  const totalCardBytes = useMemo(() => {
    if (isFolderSource) {
      return totalMediaBytes;
    }
    if (driveInfo && Number.isFinite(driveInfo.total_bytes) && driveInfo.total_bytes > 0) {
      return driveInfo.total_bytes;
    }
    const statsTotal = finiteNonNeg(stats.total_bytes);
    if (statsTotal > 0) {
      return isMockCard ? statsTotal * 1.25 : Math.max(statsTotal * 1.25, 64 * 1024 * 1024 * 1024);
    }
    return isMockCard ? 0 : 128 * 1024 * 1024 * 1024;
  }, [isFolderSource, isMockCard, totalMediaBytes, driveInfo, stats.total_bytes]);

  const totalUsedBytes =
    driveInfo && Number.isFinite(driveInfo.used_bytes) && driveInfo.used_bytes > 0
      ? driveInfo.used_bytes
      : totalMediaBytes;

  const otherSystemBytes = isFolderSource ? 0 : Math.max(0, totalUsedBytes - totalMediaBytes);
  const hasExplicitFreeBytes =
    driveInfo !== null &&
    typeof driveInfo.free_bytes === 'number' &&
    Number.isFinite(driveInfo.free_bytes) &&
    driveInfo.free_bytes >= 0;
  const freeBytes = isFolderSource
    ? 0
    : hasExplicitFreeBytes
    ? driveInfo.free_bytes
    : Math.max(0, totalCardBytes - totalUsedBytes);

  const safePercent =
    stats.total_files > 0 && Number.isFinite(stats.fully_backed_up)
      ? Math.min(100, Math.max(0, Math.round((stats.fully_backed_up / stats.total_files) * 100)))
      : 0;

  const categoryMeta = useMemo<
    Record<CanonicalSliceId, Omit<DonutSlice, 'id' | 'startAngle' | 'endAngle' | 'percentage'>>
  >(
    () => ({
      fully_backed_up: {
        filterId: 'SAFE_TO_FORMAT',
        label: 'Fully Backed Up',
        bytes: fullyBackedUpBytes,
        files: stats.fully_backed_up,
        color: '#4cc38a',
        glowColor: 'none',
        dotColor: 'bg-[#4cc38a]',
        isMedia: true,
      },
      local_only: {
        filterId: 'LOCAL_ONLY',
        label: 'Local Only',
        bytes: localOnlyBytes,
        files: stats.local_only,
        color: '#60a5fa',
        glowColor: 'none',
        dotColor: 'bg-[#60a5fa]',
        isMedia: true,
      },
      cloud_only: {
        filterId: 'CLOUD_ONLY',
        label: 'Cloud Only',
        bytes: cloudOnlyBytes,
        files: stats.cloud_only,
        color: '#a78bfa',
        glowColor: 'none',
        dotColor: 'bg-[#a78bfa]',
        isMedia: true,
      },
      new_count: {
        filterId: 'NEW',
        label: 'New / Not Uploaded',
        bytes: newBytes,
        files: stats.new_count,
        color: '#d9a036',
        glowColor: 'none',
        dotColor: 'bg-[#d9a036]',
        isMedia: true,
      },
      other_system: {
        filterId: 'ALL',
        label: 'Other / System',
        bytes: otherSystemBytes > 50 * 1024 * 1024 ? otherSystemBytes : 0,
        color: '#3f3f46',
        glowColor: 'none',
        dotColor: 'bg-[#3f3f46]',
        isMedia: false,
      },
      free_space: {
        filterId: 'ALL',
        label: 'Free Storage',
        bytes: freeBytes,
        color: '#1c1c1f',
        glowColor: 'none',
        dotColor: 'bg-[#27272a]',
        isMedia: false,
      },
    }),
    [
      fullyBackedUpBytes,
      localOnlyBytes,
      cloudOnlyBytes,
      newBytes,
      otherSystemBytes,
      freeBytes,
      stats.fully_backed_up,
      stats.local_only,
      stats.cloud_only,
      stats.new_count,
    ]
  );

  const targetFractions = useMemo<FractionMap>(() => {
    const raw = zeroFractions();
    if (totalCardBytes <= 0) return raw;
    let sum = 0;
    for (const id of CANONICAL_SLICE_IDS) {
      const f = Math.min(1, Math.max(0, categoryMeta[id].bytes / totalCardBytes));
      raw[id] = f;
      sum += f;
    }
    if (sum > 0) {
      for (const id of CANONICAL_SLICE_IDS) {
        raw[id] = raw[id] / sum;
      }
    }
    return raw;
  }, [categoryMeta, totalCardBytes]);

  const [animatedFractions, setAnimatedFractions] = useState<FractionMap>(targetFractions);
  const currentFractionsRef = useRef<FractionMap>(targetFractions);
  const rafRef = useRef<number | null>(null);

  useEffect(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }

    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const from = { ...currentFractionsRef.current };
    const to = targetFractions;
    const maxDelta = CANONICAL_SLICE_IDS.reduce(
      (maxD, id) => Math.max(maxD, Math.abs(to[id] - from[id])),
      0
    );

    if (prefersReducedMotion || maxDelta < 1e-5) {
      currentFractionsRef.current = to;
      setAnimatedFractions(to);
      return;
    }

    const startTime = performance.now();
    const tick = (now: number) => {
      const elapsed = now - startTime;
      const progress = Math.min(1, elapsed / ANIMATION_DURATION_MS);
      const eased = easeOutCubic(progress);

      const next = zeroFractions();
      for (const id of CANONICAL_SLICE_IDS) {
        next[id] = from[id] + (to[id] - from[id]) * eased;
      }
      currentFractionsRef.current = next;
      setAnimatedFractions(next);

      if (progress < 1) {
        rafRef.current = requestAnimationFrame(tick);
      } else {
        currentFractionsRef.current = to;
        rafRef.current = null;
      }
    };

    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [targetFractions]);

  const slices = useMemo<DonutSlice[]>(() => {
    const fractionSum = CANONICAL_SLICE_IDS.reduce(
      (acc, id) => acc + Math.max(0, Number.isFinite(animatedFractions[id]) ? animatedFractions[id] : 0),
      0
    );
    if (fractionSum <= 0) return [];

    const visibleIds = CANONICAL_SLICE_IDS.filter((id) => {
      const val = Number.isFinite(animatedFractions[id]) ? animatedFractions[id] : 0;
      return (val / fractionSum) * 360 >= 0.15;
    });
    if (visibleIds.length === 0) return [];

    const categoryTotalBytes = CANONICAL_SLICE_IDS.reduce((acc, id) => acc + categoryMeta[id].bytes, 0);
    const pctDenominator = Math.max(totalCardBytes, categoryTotalBytes);

    const hasMultiple = visibleIds.length > 1;
    let currentAngle = 0;

    return visibleIds.map((id) => {
      const val = Number.isFinite(animatedFractions[id]) ? Math.max(0, animatedFractions[id]) : 0;
      const normalizedFraction = val / fractionSum;
      const angleSpan = normalizedFraction * 360;
      const halfGap = hasMultiple ? Math.min(0.75, angleSpan * 0.25) : 0;

      const start = currentAngle + halfGap;
      const end = currentAngle + angleSpan - halfGap;
      currentAngle += angleSpan;

      const meta = categoryMeta[id];
      const targetPct = pctDenominator > 0 ? Math.min(100, Math.max(0, (meta.bytes / pctDenominator) * 100)) : 0;

      return {
        id,
        ...meta,
        startAngle: start,
        endAngle: Math.max(start + 0.01, end),
        percentage: Number(targetPct.toFixed(1)),
      };
    });
  }, [animatedFractions, categoryMeta, totalCardBytes]);

  const activeHoveredSlice = useMemo(() => {
    if (!hoveredSliceId) return null;
    return slices.find((s) => s.id === hoveredSliceId) || null;
  }, [hoveredSliceId, slices]);

  const folderName = cardPath.split(/[/\\]/).filter(Boolean).pop() || 'FOLDER';
  const canTriggerScan = Boolean(onScanCard) && !isScanning && !isBusy;

  const centerTitle = activeHoveredSlice
    ? activeHoveredSlice.label
    : isFolderSource
    ? folderName
    : driveInfo?.label || 'SOURCE STORAGE';

  const centerDot = activeHoveredSlice ? activeHoveredSlice.color : '#ededed';

  const centerStorage = activeHoveredSlice
    ? formatBytes(activeHoveredSlice.bytes)
    : formatBytes(totalCardBytes);

  const centerSubtext = activeHoveredSlice
    ? `${activeHoveredSlice.files !== undefined ? `${activeHoveredSlice.files} files • ` : ''}${activeHoveredSlice.percentage}% of ${isFolderSource ? 'folder' : 'card'}`
    : stats.total_files === 0 && !isFolderSource && otherSystemBytes > 50 * 1024 * 1024 && canTriggerScan && !isScanning
    ? '0 media files • Click to scan'
    : `${stats.total_files} media files • ${safePercent}% Safe`;

  const cx = embedded ? 270 : 350;
  const cy = embedded ? 200 : 195;
  const R = embedded ? 132 : 135;
  const r = 90;

  const labelPositions = useMemo<LabelPosition[]>(() => {
    const labeledSlices = slices.filter((s) => s.bytes > 0 && s.endAngle - s.startAngle >= 0.35);
    if (labeledSlices.length === 0) return [];

    const rawLabels = labeledSlices.map((slice) => {
      const midAngle = (slice.startAngle + slice.endAngle) / 2;
      const angleRad = ((midAngle - 90) * Math.PI) / 180.0;

      const x0 = cx + R * Math.cos(angleRad);
      const y0 = cy + R * Math.sin(angleRad);

      const R_knee = R + (embedded ? 22 : 26);
      const x1 = cx + R_knee * Math.cos(angleRad);
      const y1 = cy + R_knee * Math.sin(angleRad);

      const isRight = Math.cos(angleRad) >= 0;
      const x2 = isRight ? x1 + (embedded ? 20 : 30) : x1 - (embedded ? 20 : 30);

      return { slice, x0, y0, x1, y1, x2, isRight };
    });

    const rightSide = rawLabels.filter((l) => l.isRight).sort((a, b) => a.y1 - b.y1);
    const leftSide = rawLabels.filter((l) => !l.isRight).sort((a, b) => a.y1 - b.y1);

    const svgHeight = embedded ? 400 : 390;
    const minY = 24;
    const maxY = svgHeight - 24;
    const minGap = 34;

    const resolveVerticalCollisions = (side: LabelPosition[]) => {
      if (side.length === 0) return;
      for (let i = 0; i < side.length; i++) {
        side[i].y1 = Math.min(maxY, Math.max(minY, side[i].y1));
      }
      for (let i = 1; i < side.length; i++) {
        if (side[i].y1 - side[i - 1].y1 < minGap) {
          side[i].y1 = side[i - 1].y1 + minGap;
        }
      }
      const last = side.length - 1;
      if (side[last].y1 > maxY) {
        side[last].y1 = maxY;
        for (let i = last - 1; i >= 0; i--) {
          if (side[i + 1].y1 - side[i].y1 < minGap) {
            side[i].y1 = Math.max(minY, side[i + 1].y1 - minGap);
          }
        }
      }
    };

    resolveVerticalCollisions(rightSide);
    resolveVerticalCollisions(leftSide);

    return [...rightSide, ...leftSide];
  }, [slices, cx, cy, R, embedded]);

  if (!isMounted || !cardPath) {
    return (
      <div className="bg-[#0b0b0c] border border-[#27272a] rounded p-6 flex flex-col md:flex-row items-center justify-between gap-6">
        <div className="flex items-center space-x-4">
          <div className="p-3 bg-[#121214] border border-[#27272a] rounded text-[#d9a036]">
            <AlertCircle className="w-6 h-6" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-[#ededed] tracking-wide">No Storage Source Selected</h3>
            <p className="text-xs text-[#8e8e98] mt-1 max-w-lg leading-relaxed">
              Insert a camera card (CFexpress / DJI Osmo / SD) or select a directory in Settings. You can also load a simulated source to test the workflow.
            </p>
          </div>
        </div>
        <div className="flex items-center space-x-2.5 shrink-0">
          <button
            type="button"
            disabled={isBusy}
            onClick={onGenerateMock}
            className="flex items-center space-x-2 px-3.5 py-2 bg-[#121214] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-[#ededed] rounded text-xs font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
          >
            <FolderPlus className="w-4 h-4 text-[#d9a036]" />
            <span>Load Demo Card</span>
          </button>
          <button
            type="button"
            onClick={onOpenSettings}
            className="flex items-center space-x-2 px-3.5 py-2 bg-[#ededed] hover:bg-white text-[#0b0b0c] rounded text-xs font-semibold transition-colors border border-[#ededed] cursor-pointer"
          >
            <SettingsIcon className="w-4 h-4" />
            <span>Select Source Path</span>
          </button>
        </div>
      </div>
    );
  }

  const chartContent = (
    <div className="w-full flex items-center justify-center py-1 select-none">
      <div className="relative w-full max-w-4xl">
        <svg
          viewBox={embedded ? '-35 0 610 400' : '0 0 700 390'}
          className="w-full h-auto overflow-visible select-none block"
          role="img"
          aria-label="CFexpress storage breakdown chart"
        >
        <circle
          cx={cx}
          cy={cy}
          r={(R + r) / 2}
          stroke="#18181b"
          strokeWidth={R - r}
          fill="none"
        />

        {slices.map((slice) => {
          const isHovered = hoveredSliceId === slice.id;
          const isActiveFilter =
            slice.isMedia && selectedFilter !== undefined && selectedFilter === slice.filterId;
          const sliceInnerR = isHovered ? r - 4 : r;
          const sliceOuterR = isHovered ? R + 10 : isActiveFilter ? R + 4 : R;
          const d = describeDonutSlice(cx, cy, sliceInnerR, sliceOuterR, slice.startAngle, slice.endAngle);
          if (!d) return null;

          return (
            <path
              key={slice.id}
              d={d}
              fill={slice.color}
              stroke="#0b0b0c"
              strokeWidth={1.5}
              role="button"
              tabIndex={0}
              aria-label={`${slice.label}: ${formatBytes(slice.bytes)} (${slice.percentage}%). Activate to filter.`}
              className="cursor-pointer transition-[opacity] duration-200 focus:outline-none"
              style={{
                filter: 'none',
                opacity: isHovered || isActiveFilter ? 1 : 0.92,
              }}
              onMouseEnter={() => setHoveredSliceId(slice.id)}
              onMouseLeave={() => setHoveredSliceId(null)}
              onFocus={() => setHoveredSliceId(slice.id)}
              onBlur={() => setHoveredSliceId(null)}
              onClick={() => onSelectFilter(slice.filterId)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelectFilter(slice.filterId);
                }
              }}
            />
          );
        })}

        {labelPositions.map((pos) => {
          const isHovered = hoveredSliceId === pos.slice.id;
          const span = pos.slice.endAngle - pos.slice.startAngle;
          const fadeOpacity = Math.min(1, Math.max(0.15, span / 3));
          const curveD = `M ${pos.x0.toFixed(1)} ${pos.y0.toFixed(1)} Q ${pos.x1.toFixed(1)} ${pos.y1.toFixed(1)} ${pos.x2.toFixed(1)} ${pos.y1.toFixed(1)}`;

          return (
            <g
              key={`label-${pos.slice.id}`}
              className="cursor-pointer transition-opacity duration-200"
              style={{ opacity: fadeOpacity }}
              onMouseEnter={() => setHoveredSliceId(pos.slice.id)}
              onMouseLeave={() => setHoveredSliceId(null)}
              onClick={() => onSelectFilter(pos.slice.filterId)}
            >
              <path
                d={curveD}
                fill="none"
                stroke={pos.slice.color}
                strokeWidth={isHovered ? 2.5 : 1.5}
                strokeLinecap="round"
                opacity={isHovered ? 1 : 0.85}
                className="transition-opacity duration-200"
              />

              <text
                x={pos.isRight ? pos.x2 + 6 : pos.x2 - 6}
                y={pos.y1 - 3}
                textAnchor={pos.isRight ? 'start' : 'end'}
                className={`text-[11px] tracking-wide ${
                  isHovered ? 'font-black fill-white' : 'font-bold fill-zinc-200'
                }`}
              >
                {pos.slice.label}
              </text>

              <text
                x={pos.isRight ? pos.x2 + 6 : pos.x2 - 6}
                y={pos.y1 + 12}
                textAnchor={pos.isRight ? 'start' : 'end'}
                className="text-[10px] font-mono fill-zinc-400"
              >
                {formatBytes(pos.slice.bytes)} ({pos.slice.percentage}%)
                {pos.slice.files !== undefined ? ` • ${pos.slice.files}f` : ''}
              </text>
            </g>
          );
        })}
        </svg>

        {/* Hollow Centre Overlay: Interactive Hover Scan Button */}
        <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
          <button
            type="button"
            onClick={() => canTriggerScan && onScanCard?.()}
            disabled={!canTriggerScan}
            aria-label={
              isScanning
                ? 'Scanning CFexpress card'
                : canTriggerScan
                ? 'Scan CFexpress card'
                : 'CFexpress storage summary'
            }
            className={`pointer-events-auto group/center relative ${
              embedded ? 'w-[29%]' : 'w-[25%]'
            } aspect-square flex flex-col items-center justify-center text-center px-3 py-2 rounded-full transition-all duration-300 select-none ${
              canTriggerScan ? 'cursor-pointer active:scale-95' : 'cursor-default'
            }`}
            title={
              onScanCard
                ? isScanning
                  ? 'Scanning card...'
                  : isBusy
                  ? 'Another operation is currently running'
                  : 'Click to Scan CFexpress Card'
                : undefined
            }
          >
            <div
              className={`w-full h-full flex flex-col items-center justify-center transition-all duration-300 ${
                onScanCard
                  ? isScanning
                    ? 'opacity-0 scale-90 pointer-events-none'
                    : canTriggerScan
                    ? 'group-hover/center:opacity-0 group-hover/center:scale-90 opacity-100 scale-100'
                    : 'opacity-100'
                  : 'opacity-100'
              }`}
            >
              <div className="flex items-center justify-center gap-1.5 max-w-full px-1">
                <span
                  className="w-2 h-2 rounded-full shrink-0"
                  style={{ backgroundColor: centerDot }}
                />
                <span className="text-[10px] sm:text-[11px] font-semibold text-[#a1a1aa] leading-tight text-center break-words line-clamp-2">
                  {centerTitle}
                </span>
              </div>
              <span className="text-base sm:text-xl font-bold text-[#ededed] tracking-tight mt-1 leading-none font-mono">
                {centerStorage}
              </span>
              <span className="text-[9px] sm:text-[10px] text-[#8e8e98] font-medium mt-1 leading-tight text-center max-w-[92%] break-words">
                {centerSubtext}
              </span>
            </div>

            {onScanCard && (
              <div
                className={`absolute inset-0 rounded-full flex flex-col items-center justify-center px-3 bg-[#121214]/95 hover:bg-[#1c1c1f] border border-[#3f3f46] transition-all duration-200 ${
                  isScanning
                    ? 'opacity-100 scale-100 pointer-events-auto'
                    : canTriggerScan
                    ? 'opacity-0 scale-95 group-hover/center:opacity-100 group-hover/center:scale-100 pointer-events-none group-hover/center:pointer-events-auto'
                    : 'opacity-0 pointer-events-none'
                }`}
              >
                <RefreshCw
                  className={`w-6 h-6 sm:w-7 sm:h-7 text-[#ededed] mb-1 transition-transform duration-300 ${
                    isScanning ? 'animate-spin text-[#ededed]' : 'group-hover/center:rotate-90'
                  }`}
                />
                <span className="text-[11px] sm:text-xs font-semibold text-[#ededed] tracking-wider uppercase leading-tight">
                  {isScanning ? 'Scanning...' : isFolderSource ? 'Scan Folder' : 'Scan Source'}
                </span>
                <span className="text-[9px] sm:text-[10px] text-[#8e8e98] font-mono mt-0.5 leading-tight">
                  {isScanning ? 'Please wait' : 'Click to refresh'}
                </span>
              </div>
            )}
          </button>
        </div>
      </div>
    </div>
  );

  if (embedded) {
    return <div className="w-full h-full flex items-center justify-center">{chartContent}</div>;
  }

  return (
    <div className="bg-[#0b0b0c] border border-[#27272a] rounded p-4 sm:p-5">
      {chartContent}
    </div>
  );
});
StorageDonutHero.displayName = 'StorageDonutHero';
