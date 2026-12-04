import React, { useEffect, useRef, useState } from 'react';
import { Check, Search } from 'lucide-react';

interface FilterOption {
  label: string;
  checked?: boolean;
}

interface FilterGroup {
  name: string;
  source: 'TEXT' | 'IMAGE';
  options: FilterOption[];
}

interface SearchTile {
  rank: string;
  title: string;
  note: string;
  matched: boolean;
  imageSrc?: string;
}

const BASE_WIDTH = 700;

const PHOTO_PINS: Array<{ label: string; positionClass: string }> = [
  { label: 'Chelsea style', positionClass: 'left-2.5 top-2.5' },
  { label: 'Pull tab', positionClass: 'right-2.5 top-2.5' },
  { label: 'Low heel', positionClass: 'left-2.5 bottom-2.5' },
  { label: 'Rubber sole', positionClass: 'right-2.5 bottom-2.5' },
];

const ENRICHED_FILTERS: FilterGroup[] = [
  {
    name: 'Waterproof',
    source: 'TEXT',
    options: [
      { label: 'Yes', checked: true },
      { label: 'No' },
    ],
  },
  {
    name: 'Width',
    source: 'TEXT',
    options: [
      { label: 'Standard' },
      { label: 'Wide', checked: true },
    ],
  },
  {
    name: 'Style',
    source: 'IMAGE',
    options: [
      { label: 'Chelsea', checked: true },
      { label: 'Lace-up' },
    ],
  },
  {
    name: 'Heel',
    source: 'IMAGE',
    options: [
      { label: 'Flat' },
      { label: 'Low', checked: true },
      { label: 'High' },
    ],
  },
];

const TODAY_TILES: SearchTile[] = [
  {
    rank: '#1',
    title: 'Lace-up hiking boot',
    note: 'Not chelsea',
    matched: false,
  },
  {
    rank: '#2',
    title: 'Suede chelsea boot',
    note: 'Not waterproof',
    matched: false,
  },
  {
    rank: '#3',
    title: 'Black chelsea boot',
    note: 'Standard fit only',
    matched: false,
  },
  {
    rank: '#4',
    title: 'Leather chelsea boot',
    note: 'Right one, ranked last',
    matched: true,
    imageSrc: './hero-boot-1.jpg',
  },
];

const AFTER_TILES: SearchTile[] = [
  {
    rank: '#1',
    title: 'Leather chelsea boot',
    note: 'Waterproof · Wide',
    matched: true,
    imageSrc: './hero-boot-1.jpg',
  },
  {
    rank: '#2',
    title: 'Rubber-sole chelsea boot',
    note: 'Waterproof · Wide',
    matched: true,
    imageSrc: './hero-boot-2.jpg',
  },
  {
    rank: '#3',
    title: 'Wide fit chelsea boot',
    note: 'Waterproof · Wide',
    matched: true,
  },
];

const StepHeading: React.FC<{ step: number; label: string }> = ({ step, label }) => (
  <div className="mb-2 flex items-center gap-2 text-[10.5px] font-extrabold uppercase tracking-[0.08em] text-[#6b7280]">
    <span className="inline-flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full bg-[#1d2330] text-[10px] font-bold tracking-normal text-white">
      {step}
    </span>
    <span>{label}</span>
  </div>
);

const SourceBadge: React.FC<{ source: 'TEXT' | 'IMAGE' }> = ({ source }) => (
  <span
    className={`rounded-[4px] px-1.5 py-[1px] text-[9px] font-extrabold leading-tight ${
      source === 'TEXT'
        ? 'bg-[#eef1f6] text-[#475569]'
        : 'bg-[#e9f0ff] text-[#2563eb]'
    }`}
  >
    {source}
  </span>
);

const ProductTileCard: React.FC<{ tile: SearchTile }> = ({ tile }) => (
  <div
    className={`relative flex flex-col overflow-hidden rounded-[9px] border ${
      tile.matched
        ? 'border-[#9fd8b5] bg-[#f6fcf8]'
        : 'border-[#e6e8ee] bg-white'
    }`}
  >
    <div
      className={`flex h-[58px] items-center justify-center ${
        tile.imageSrc ? 'bg-white p-0.5' : 'bg-[#f1f3f7] text-[9px] text-[#a0a8b5]'
      }`}
    >
      {tile.imageSrc ? (
        <img
          src={tile.imageSrc}
          alt={tile.title}
          className="h-full w-full object-contain"
        />
      ) : (
        <span>photo</span>
      )}
    </div>

    <span className="absolute left-1 top-1 rounded-[5px] border border-[#e6e8ee] bg-white px-1 text-[8.5px] font-extrabold leading-[14px] text-[#6b7280]">
      {tile.rank}
    </span>
    <span
      className={`absolute right-1 top-1 flex h-[15px] w-[15px] items-center justify-center rounded-full text-[9px] font-extrabold text-white ${
        tile.matched ? 'bg-[#1f9d55]' : 'bg-[#d64545]'
      }`}
      aria-label={tile.matched ? 'Match' : 'Mismatch'}
    >
      {tile.matched ? '✓' : '×'}
    </span>

    <div className="px-1.5 py-1.5 leading-[1.2]">
      <b className="block text-[10px] font-bold text-[#1d2330]">{tile.title}</b>
      <small
        className={`mt-0.5 block text-[9px] leading-[1.2] ${
          tile.matched ? 'text-[#1f9d55]' : 'text-[#d64545]'
        }`}
      >
        {tile.note}
      </small>
    </div>
  </div>
);

/**
 * Interactive-style editorial showcase diagram illustrating how hidden text and image
 * attributes are extracted into structured filters and search results. Scales
 * proportionally inside its right-hand hero container so the left hero stays intact.
 */
export const HeroDarkDataShowcase: React.FC = () => {
  const containerRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const [containerWidth, setContainerWidth] = useState<number>(480);
  const [cardHeight, setCardHeight] = useState<number>(610);

  useEffect(() => {
    const containerEl = containerRef.current;
    const cardEl = cardRef.current;
    if (!containerEl || !cardEl) return;

    const measure = () => {
      const nextWidth = containerEl.getBoundingClientRect().width;
      const nextHeight = cardEl.offsetHeight;
      if (nextWidth > 0) {
        setContainerWidth(nextWidth);
      }
      if (nextHeight > 0) {
        setCardHeight(nextHeight);
      }
    };

    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(containerEl);
    observer.observe(cardEl);
    return () => observer.disconnect();
  }, []);

  const isScaledDesktop = containerWidth >= 380;
  const scale = isScaledDesktop ? Math.min(1, containerWidth / BASE_WIDTH) : 1;

  return (
    <div
      ref={containerRef}
      style={
        isScaledDesktop
          ? { height: `${Math.ceil(cardHeight * scale)}px` }
          : undefined
      }
      className="relative w-full min-w-0"
    >
      <div
        ref={cardRef}
        style={
          isScaledDesktop
            ? {
                position: 'absolute',
                top: 0,
                left: 0,
                width: `${BASE_WIDTH}px`,
                transform: `scale(${scale})`,
                transformOrigin: 'top left',
              }
            : { width: '100%' }
        }
        className="rounded-[22px] border border-[#d6dce4] bg-white p-4 shadow-[0_14px_34px_-14px_rgba(15,23,42,0.10)]"
      >
        {/* Card Header */}
        <div className="flex items-center justify-between gap-2 border-b border-[#e6e8ee] pb-3">
          <div className="flex items-center gap-2">
            <span className="h-2 w-2 shrink-0 rounded-full bg-[#ff7a00]" />
            <span className="text-[12.5px] font-bold uppercase tracking-[0.1em] text-[#1d2330]">
              What Dark Data Reveals
            </span>
          </div>
          <span className="shrink-0 rounded-[7px] border border-[#f6c79c] bg-[#fff7f2] px-2.5 py-0.5 text-[11px] font-bold text-[#d36500]">
            Before &rarr; After
          </span>
        </div>

        {/* Two-Column Visual Diagram */}
        <div
          className={`mt-3.5 grid ${
            isScaledDesktop
              ? 'grid-cols-[minmax(0,0.95fr)_minmax(0,1.05fr)] gap-3.5'
              : 'grid-cols-1 gap-3.5'
          }`}
        >
          {/* Left Column: Steps 1 & 2 */}
          <div className="flex min-w-0 flex-col justify-between">
            <div>
              <StepHeading step={1} label="TODAY · HIDDEN IN PAGE TEXT AND IMAGES" />

              {/* Annotated Chelsea Boot Photo */}
              <div className="relative h-[178px] overflow-hidden rounded-[12px] border border-[#e6e8ee] bg-white">
                <img
                  src="./hero-boot-1.jpg"
                  alt="Black leather chelsea boot"
                  className="h-full w-full object-contain p-2"
                />
                {PHOTO_PINS.map((pin) => (
                  <span
                    key={pin.label}
                    className={`absolute inline-flex items-center gap-1 rounded-[10px] border-[1.5px] border-[#2563eb] bg-white/95 px-[8px] py-[2px] text-[10.5px] font-bold text-[#2563eb] shadow-[0_3px_8px_rgba(37,99,235,0.16)] ${pin.positionClass}`}
                  >
                    <span className="h-[6px] w-[6px] shrink-0 rounded-full bg-[#2563eb]" />
                    <span>{pin.label}</span>
                  </span>
                ))}
              </div>

              {/* Product Description Extract */}
              <div className="mt-2 rounded-[10px] border border-[#e6e8ee] bg-[#f7f8fa] px-3 py-2 text-[12px] leading-[1.55] text-[#4b5563]">
                <small className="mb-0.5 block text-[9.5px] font-extrabold uppercase tracking-[0.09em] text-[#6b7280]">
                  PRODUCT DESCRIPTION
                </small>
                &ldquo;Crafted in{' '}
                <mark className="rounded-[2px] border-b-2 border-[#ff7a00] bg-[#ffe2c4] px-[2px] font-bold text-[#1d2330]">
                  waterproof
                </mark>{' '}
                full-grain{' '}
                <mark className="rounded-[2px] border-b-2 border-[#ff7a00] bg-[#ffe2c4] px-[2px] font-bold text-[#1d2330]">
                  leather
                </mark>
                , in a{' '}
                <mark className="rounded-[2px] border-b-2 border-[#ff7a00] bg-[#ffe2c4] px-[2px] font-bold text-[#1d2330]">
                  wide fit
                </mark>{' '}
                for all-day comfort&hellip;&rdquo;
              </div>

              {/* Enrichment Divider */}
              <div className="my-2.5 flex items-center gap-2">
                <span className="h-px flex-1 bg-[#e6e8ee]" />
                <span className="rounded-full border border-[#f6c79c] bg-white px-2.5 py-[3px] text-[10px] font-extrabold tracking-[0.06em] text-[#d36500]">
                  &darr; DARK DATA ENRICHMENT
                </span>
                <span className="h-px flex-1 bg-[#e6e8ee]" />
              </div>

              <StepHeading step={2} label="AFTER · NOW IN FILTERS AND SEARCH" />

              {/* Enriched Filter Checkboxes */}
              <div className="rounded-[12px] border-[1.5px] border-[#f6c79c] bg-[#fff4ea] px-3 py-2.5">
                <div className="grid grid-cols-2 gap-x-3 gap-y-2">
                  {ENRICHED_FILTERS.map((group) => (
                    <div key={group.name} className="min-w-0">
                      <h6 className="mb-1 flex items-center gap-1.5 text-[11.5px] font-bold text-[#1d2330]">
                        <span>{group.name}</span>
                        <SourceBadge source={group.source} />
                      </h6>
                      <div className="flex flex-wrap gap-x-2.5 gap-y-0.5">
                        {group.options.map((opt) => (
                          <span
                            key={opt.label}
                            className={`inline-flex items-center gap-1 whitespace-nowrap text-[11px] ${
                              opt.checked
                                ? 'font-bold text-[#1d2330]'
                                : 'text-[#4b5563]'
                            }`}
                          >
                            <span
                              className={`inline-flex h-[11px] w-[11px] shrink-0 items-center justify-center rounded-[3px] ${
                                opt.checked
                                  ? 'border border-[#1f9d55] bg-[#1f9d55] text-white'
                                  : 'border-[1.5px] border-[#94a3b8] bg-white'
                              }`}
                            >
                              {opt.checked && <Check className="h-2 w-2 stroke-[3.5]" />}
                            </span>
                            <span>{opt.label}</span>
                          </span>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {/* Source Legend */}
            <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-[#6b7280]">
              <span className="inline-flex items-center gap-1">
                <SourceBadge source="TEXT" />
                <span>found in the page text</span>
              </span>
              <span className="inline-flex items-center gap-1">
                <SourceBadge source="IMAGE" />
                <span>found in the product photo</span>
              </span>
            </div>
          </div>

          {/* Right Column: Step 3 */}
          <div className="flex min-w-0 flex-col">
            <StepHeading step={3} label="WHAT THE SHOPPER SEES" />

            <div className="flex flex-1 flex-col justify-between gap-2">
              {/* TODAY Search View */}
              <div className="flex flex-col gap-1.5 rounded-[12px] border border-[#e6e8ee] bg-white p-2.5">
                <div className="text-[10px] font-extrabold uppercase tracking-[0.1em] text-[#d64545]">
                  TODAY
                </div>
                <div className="flex items-center gap-1.5 rounded-[10px] border border-[#cfd5df] bg-white px-2 py-1 text-[10.5px] text-[#374151]">
                  <Search className="h-3 w-3 shrink-0 text-[#6b7280]" />
                  <span className="truncate">waterproof wide fit chelsea boots</span>
                </div>
                <div className="flex flex-wrap gap-1">
                  {['Brand', 'Colour', 'Size'].map((chip) => (
                    <span
                      key={chip}
                      className="rounded-[7px] border border-[#e6e8ee] px-1.5 py-[1px] text-[9.5px] text-[#6b7280]"
                    >
                      {chip}
                    </span>
                  ))}
                </div>
                <div
                  className={`grid gap-1.5 ${
                    isScaledDesktop ? 'grid-cols-4' : 'grid-cols-2'
                  }`}
                >
                  {TODAY_TILES.map((tile) => (
                    <ProductTileCard key={tile.rank} tile={tile} />
                  ))}
                </div>
                <div className="rounded-[6px] bg-[#fdecec] px-2 py-1 text-center text-[10.5px] font-extrabold text-[#d64545]">
                  4 results · 3 wrong · right one ranked last
                </div>
              </div>

              {/* Transition Label */}
              <div className="text-center text-[10px] font-extrabold uppercase tracking-[0.09em] text-[#6b7280]">
                &darr; AFTER DARK DATA ENRICHMENT
              </div>

              {/* AFTER Search View */}
              <div className="flex flex-col gap-1.5 rounded-[12px] border border-[#e6e8ee] bg-white p-2.5">
                <div className="text-[10px] font-extrabold uppercase tracking-[0.1em] text-[#1f9d55]">
                  AFTER
                </div>
                <div className="flex items-center gap-1.5 rounded-[10px] border border-[#cfd5df] bg-white px-2 py-1 text-[10.5px] text-[#374151]">
                  <Search className="h-3 w-3 shrink-0 text-[#6b7280]" />
                  <span className="truncate">waterproof wide fit chelsea boots</span>
                </div>
                <div className="flex flex-wrap gap-1">
                  {['✓ Waterproof', '✓ Wide', '✓ Chelsea'].map((chip) => (
                    <span
                      key={chip}
                      className="rounded-[7px] border border-[#1f9d55] bg-[#eaf7ef] px-1.5 py-[1px] text-[9.5px] font-bold text-[#1f9d55]"
                    >
                      {chip}
                    </span>
                  ))}
                </div>
                <div className="grid grid-cols-3 gap-1.5">
                  {AFTER_TILES.map((tile) => (
                    <ProductTileCard key={tile.rank} tile={tile} />
                  ))}
                </div>
                <div className="rounded-[6px] bg-[#eaf7ef] px-2 py-1 text-center text-[10.5px] font-extrabold text-[#1f9d55]">
                  9 results · all match
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
