import React from 'react';

interface FooterProps {
  logoSrc?: string;
}

export const Footer: React.FC<FooterProps> = ({ logoSrc = './mobius-logo.png' }) => {
  return (
    <footer className="mt-16 border-t border-[#e5e5e5] bg-[#f8f8f8]">
      <div className="mx-auto flex max-w-[1280px] flex-col items-start justify-between gap-4 px-4 py-8 sm:flex-row sm:items-center sm:px-6 lg:px-8">
        <div className="flex items-center gap-3.5">
          <img
            src={logoSrc}
            alt="Mobius Technologies and Services"
            className="h-7 w-auto object-contain"
          />
          <span className="h-5 w-px bg-[#cccccc]" />
          <p className="text-[13px] font-medium text-[#4a5b6d]">
            Dark Data Solution · Automated Catalogue &amp; Search
          </p>
        </div>
        <p className="text-[12px] text-[#4a5b6d]">
          Mobius Technologies and Services · Enterprise Merchandising Audit
        </p>
      </div>
    </footer>
  );
};
