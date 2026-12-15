// The user's three-lamps logo, top left on every screen.
export const LOGO = `
<svg viewBox="0 0 48 40" role="img" aria-label="Three lamps logo">
  <defs>
    <radialGradient id="lg-halo"><stop offset="0" stop-color="#FFE44D" stop-opacity=".55"/><stop offset="1" stop-color="#FFE44D" stop-opacity="0"/></radialGradient>
    <linearGradient id="lg-stem" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFE44D"/><stop offset="1" stop-color="#8B5424"/></linearGradient>
  </defs>
  <path d="M6.6 34 Q24 30.8 41.4 34 Q24 34.8 6.6 34 Z" fill="#8B5424"/>
  <g stroke="url(#lg-stem)" stroke-width="0.9" fill="none" stroke-linecap="round" stroke-linejoin="round">
    <path d="M15.7 26.8 V33"/><path d="M14.8 26.8 V30.2 L14.1 30.9 V33"/><path d="M16.6 26.8 V30 L17.3 30.7 V33"/>
    <path d="M24 21.4 V33"/><path d="M22.7 21.4 V28.4 L21.7 29.4 V33"/><path d="M25.3 21.4 V28 L26.3 29 V33"/>
    <path d="M32.3 25.7 V33"/><path d="M31.3 25.7 V29.8 L30.6 30.5 V33"/><path d="M33.3 25.7 V29.6 L34 30.3 V33"/>
  </g>
  <g fill="#FFE44D"><circle cx="14.8" cy="29.8" r=".75"/><circle cx="16.6" cy="29.3" r=".75"/><circle cx="22.7" cy="27.4" r=".85"/>
    <circle cx="25.3" cy="26.6" r=".85"/><circle cx="31.3" cy="29" r=".75"/><circle cx="33.3" cy="28.6" r=".75"/></g>
  <circle cx="15.7" cy="24.4" r="5.2" fill="url(#lg-halo)"/><circle cx="24" cy="18" r="7.3" fill="url(#lg-halo)"/><circle cx="32.3" cy="23.1" r="5.4" fill="url(#lg-halo)"/>
  <g fill="#FFE44D" stroke="#FFF6B0" stroke-width=".35">
    <circle cx="15.7" cy="24.4" r="3"/><circle cx="24" cy="18" r="4.3"/><circle cx="32.3" cy="23.1" r="3.2"/>
  </g>
  <circle cx="35.4" cy="23.1" r="1" fill="#101a2c"/>
</svg>`;
