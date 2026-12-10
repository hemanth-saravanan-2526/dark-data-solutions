import React, { useEffect, useRef, useState } from 'react';
import './HeroDarkDataShowcase.css';

const BASE_WIDTH = 780;

/**
 * Interactive-style editorial showcase diagram illustrating how hidden text and image
 * attributes are extracted into structured filters and search results. Scales
 * proportionally inside its right-hand hero container so the left hero stays intact.
 */
export const HeroDarkDataShowcase: React.FC = () => {
  const containerRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const [containerWidth, setContainerWidth] = useState<number>(480);
  const [cardHeight, setCardHeight] = useState<number>(560);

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
        className={`dds-v3 card${isScaledDesktop ? '' : ' dds-v3--mobile'}`}
      >
        <div className="hd">
          <b>WHAT DARK DATA REVEALS</b>
          <span className="pill">Before &rarr; After</span>
        </div>

        <div className="cols">
          <div className="L">
            <div className="step">
              <em>1</em>TODAY &middot; HIDDEN IN PAGE TEXT AND IMAGES
            </div>
            <div
              className="photo"
              style={{ backgroundImage: "url('./hero-boot-1.jpg')" }}
            >
              <span className="pin" style={{ left: '10px', top: '12px' }}>
                Chelsea style
              </span>
              <span className="pin" style={{ right: '10px', top: '12px' }}>
                Pull tab
              </span>
              <span className="pin" style={{ left: '10px', bottom: '12px' }}>
                Low heel
              </span>
              <span className="pin" style={{ right: '10px', bottom: '12px' }}>
                Rubber sole
              </span>
            </div>

            <div className="txt">
              <small>PRODUCT DESCRIPTION</small>
              &ldquo;Crafted in <mark>waterproof</mark> full-grain <mark>leather</mark>, in a{' '}
              <mark>wide fit</mark> for all-day comfort&hellip;&rdquo;
            </div>

            <div className="arrow">
              <span>&darr; DARK DATA ENRICHMENT</span>
            </div>

            <div className="step">
              <em>2</em>AFTER &middot; NOW IN FILTERS AND SEARCH
            </div>
            <div className="after">
              <div className="fg">
                <div className="f">
                  <h6>
                    Waterproof <span className="src t">TEXT</span>
                  </h6>
                  <label className="on">
                    <i />
                    Yes
                  </label>
                  <label>
                    <i />
                    No
                  </label>
                </div>
                <div className="f">
                  <h6>
                    Width <span className="src t">TEXT</span>
                  </h6>
                  <label>
                    <i />
                    Standard
                  </label>
                  <label className="on">
                    <i />
                    Wide
                  </label>
                </div>
                <div className="f">
                  <h6>
                    Style <span className="src i">IMAGE</span>
                  </h6>
                  <label className="on">
                    <i />
                    Chelsea
                  </label>
                  <label>
                    <i />
                    Lace-up
                  </label>
                </div>
                <div className="f">
                  <h6>
                    Heel <span className="src i">IMAGE</span>
                  </h6>
                  <label>
                    <i />
                    Flat
                  </label>
                  <label className="on">
                    <i />
                    Low
                  </label>
                  <label>
                    <i />
                    High
                  </label>
                </div>
              </div>
            </div>

            <div className="foot" style={{ marginTop: '14px' }}>
              <span>
                <span className="src t">TEXT</span> found in the page text
              </span>
              <span>
                <span className="src i">IMAGE</span> found in the product photo
              </span>
            </div>
          </div>

          <div className="R">
            <div className="step">
              <em>3</em>WHAT THE SHOPPER SEES
            </div>
            <div className="two">
              <div className="sv">
                <div className="t b">TODAY</div>
                <div className="sb">🔍 waterproof wide fit chelsea boots</div>
                <div className="fc">
                  <span>Brand</span>
                  <span>Colour</span>
                  <span>Size</span>
                </div>
                <div className="tg f4">
                  <div className="tt x">
                    <div className="ti">photo</div>
                    <span className="rk">#1</span>
                    <em>&times;</em>
                    <div className="tn">
                      <b>Lace-up hiking boot</b>
                      <small>Not chelsea</small>
                    </div>
                  </div>
                  <div className="tt x">
                    <div className="ti">photo</div>
                    <span className="rk">#2</span>
                    <em>&times;</em>
                    <div className="tn">
                      <b>Suede chelsea boot</b>
                      <small>Not waterproof</small>
                    </div>
                  </div>
                  <div className="tt x">
                    <div className="ti">photo</div>
                    <span className="rk">#3</span>
                    <em>&times;</em>
                    <div className="tn">
                      <b>Black chelsea boot</b>
                      <small>Standard fit only</small>
                    </div>
                  </div>
                  <div className="tt k">
                    <div
                      className="ti"
                      style={{
                        backgroundImage: "url('./hero-boot-1.jpg')",
                        backgroundColor: '#fff',
                      }}
                    />
                    <span className="rk">#4</span>
                    <em>&#10003;</em>
                    <div className="tn">
                      <b>Leather chelsea boot</b>
                      <small>Right one, ranked last</small>
                    </div>
                  </div>
                </div>
                <div className="res b">4 results &middot; 3 wrong &middot; right one ranked last</div>
              </div>

              <div className="vs">&darr; AFTER DARK DATA ENRICHMENT</div>

              <div className="sv">
                <div className="t a">AFTER</div>
                <div className="sb">🔍 waterproof wide fit chelsea boots</div>
                <div className="fc">
                  <span className="on">&#10003; Waterproof</span>
                  <span className="on">&#10003; Wide</span>
                  <span className="on">&#10003; Chelsea</span>
                </div>
                <div className="tg f3">
                  <div className="tt k">
                    <div
                      className="ti"
                      style={{
                        backgroundImage: "url('./hero-boot-1.jpg')",
                        backgroundColor: '#fff',
                      }}
                    />
                    <span className="rk">#1</span>
                    <em>&#10003;</em>
                    <div className="tn">
                      <b>Leather chelsea boot</b>
                      <small>Waterproof &middot; Wide</small>
                    </div>
                  </div>
                  <div className="tt k">
                    <div
                      className="ti"
                      style={{
                        backgroundImage: "url('./hero-boot-2.jpg')",
                        backgroundColor: '#fff',
                      }}
                    />
                    <span className="rk">#2</span>
                    <em>&#10003;</em>
                    <div className="tn">
                      <b>Rubber-sole chelsea boot</b>
                      <small>Waterproof &middot; Wide</small>
                    </div>
                  </div>
                  <div className="tt k">
                    <div className="ti">photo</div>
                    <span className="rk">#3</span>
                    <em>&#10003;</em>
                    <div className="tn">
                      <b>Wide fit chelsea boot</b>
                      <small>Waterproof &middot; Wide</small>
                    </div>
                  </div>
                </div>
                <div className="res a">9 results &middot; all match</div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
