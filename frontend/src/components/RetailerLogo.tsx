import React, { useState } from 'react';

interface RetailerLogoProps {
  logoUrl?: string | null;
  retailerName: string;
  domain?: string;
  size?: 'sm' | 'md' | 'lg';
}

export const RetailerLogo: React.FC<RetailerLogoProps> = ({
  logoUrl,
  retailerName,
  domain,
  size = 'md',
}) => {
  const [failed, setFailed] = useState(false);

  const boxClass =
    size === 'lg'
      ? 'h-14 w-14 rounded-[12px] px-2'
      : size === 'sm'
        ? 'h-9 w-9 rounded-[8px] px-1.5'
        : 'h-11 w-11 rounded-[10px] px-2';

  const initials = (retailerName || domain || 'ST')
    .replace(/[^A-Za-z0-9]/g, '')
    .slice(0, 2)
    .toUpperCase();

  return (
    <div
      className={`flex shrink-0 items-center justify-center overflow-hidden border border-[#e5e5e5] bg-white ${boxClass}`}
      title={retailerName}
    >
      {logoUrl && !failed ? (
        <img
          src={logoUrl}
          alt={`${retailerName} logo`}
          onError={() => setFailed(true)}
          className="max-h-full max-w-full object-contain"
        />
      ) : (
        <span className="text-[12px] font-extrabold tracking-wide text-[#4a5b6d]">
          {initials || 'ST'}
        </span>
      )}
    </div>
  );
};
