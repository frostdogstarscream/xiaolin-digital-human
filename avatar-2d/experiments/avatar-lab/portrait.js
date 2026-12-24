/* Self-contained fictional client rig. No frame, audio or camera fetches. */
(() => {
  "use strict";
  class StudioPortrait extends HTMLElement {
    connectedCallback() {
      if (this.shadowRoot) return;
      const root = this.attachShadow({mode:"open"});
      const cyan = this.getAttribute("look") === "cyan";
      const iris = this.getAttribute("look") === "iris";
      const shell = cyan ? ["#83e0e0","#439aba","#276084"] :
        iris ? ["#d2c2ff","#9484df","#5e52ad"] : ["#ffd791","#ef995d","#b95537"];
      const ink = "#143244";
      root.innerHTML = `<style>:host{display:block}svg{display:block;width:100%;height:100%;overflow:visible}</style>
        <svg viewBox="0 0 320 310" role="img" aria-label="虚构角色口型">
          <defs>
            <linearGradient id="coat" x2=".65" y2="1">
              <stop stop-color="${shell[0]}"/><stop offset=".66" stop-color="${shell[1]}"/><stop offset="1" stop-color="${shell[2]}"/>
            </linearGradient>
            <radialGradient id="screen" cx=".4" cy=".16" r=".9"><stop stop-color="#325569"/><stop offset="1" stop-color="#0c2231"/></radialGradient>
          </defs>
          <ellipse cx="160" cy="287" rx="87" ry="9" fill="${ink}" opacity=".09"/>
          <g id="body">
            <rect x="85" y="218" width="39" height="55" rx="19.5" fill="url(#coat)" transform="rotate(24 104 225)"/>
            <g id="arm"><rect x="196" y="218" width="39" height="55" rx="19.5" fill="url(#coat)" transform="rotate(-24 215 225)"/>
              <path d="M224 257l21-12" stroke="#fff8e9" stroke-width="3"/></g>
            <path d="M104 265Q101 198 160 198Q219 198 216 265Q211 287 160 287Q109 287 104 265" fill="url(#coat)"/>
            <path d="M118 227Q160 242 202 227" fill="none" stroke="${shell[2]}" stroke-width="7" opacity=".45"/>
            <circle cx="160" cy="253" r="12" fill="${ink}"/><circle cx="160" cy="253" r="6" fill="#d4ffde"/>
          </g>
          <g id="head">
            ${cyan ? '<path d="M106 91Q87 23 76 24Q57 44 67 111M204 91Q236 21 247 25Q266 51 248 111" fill="url(#coat)"/>' :
              '<path d="M160 69Q164 31 196 27" fill="none" stroke="#21475a" stroke-width="7"/><circle cx="197" cy="26" r="13" fill="url(#coat)"/>'}
            <rect x="34" y="115" width="252" height="62" rx="26" fill="${ink}"/>
            <rect x="47" y="56" width="226" height="166" rx="78" fill="url(#coat)"/>
            <path d="M79 88Q106 57 173 64" stroke="white" opacity=".62" stroke-width="5" stroke-linecap="round" fill="none"/>
            <rect x="64" y="83" width="192" height="121" rx="54" fill="#fff7dc"/>
            <rect x="70" y="89" width="180" height="109" rx="48" fill="url(#screen)"/>
            <g id="eyes" fill="#e6fff6">
              <rect x="110" y="119" width="17" height="32" rx="8.5"/>
              <rect x="193" y="119" width="17" height="32" rx="8.5"/>
            </g>
            <path d="M100 160h15M205 160h15" stroke="${shell[0]}" stroke-width="5" stroke-linecap="round"/>
            <path id="lips" fill="#e1f9df" stroke="#e1f9df" stroke-width="3" stroke-linejoin="round"/>
          </g>
        </svg>`;
      this.pose(0,0,0,"idle");
    }
    pose(aperture, smile, sec, action="idle") {
      if (![aperture,smile,sec].every(Number.isFinite)) return;
      const el = id => this.shadowRoot.getElementById(id);
      const clamp = n => Math.max(0, Math.min(1,n));
      const width = 11 + 15*clamp(smile), opening = 1 + 19*clamp(aperture);
      el("lips").setAttribute("d",`M${160-width} 161 Q160 166 ${160+width} 161 Q160 ${167+opening} ${160-width} 161Z`);
      const blink = 1-.92*Math.exp(-(((sec%3.4)-1.72)**2)/.004);
      el("eyes").setAttribute("transform",`translate(0 ${135*(1-blink)}) scale(1 ${blink})`);
      const nod = action==="nod" && sec < 1 ? 10*Math.sin(Math.PI*sec)**2 : 0;
      const breathing = 1.8*Math.sin(sec*2.5);
      el("head").setAttribute("transform",`translate(0 ${breathing+nod}) rotate(${1.2*Math.sin(sec*2.1)} 160 208)`);
      const wave = action==="wave" ? Math.min(1,sec*3)*(121+14*Math.sin(11*sec)) : 0;
      el("arm").setAttribute("transform",`rotate(${-wave} 213 231)`);
      el("body").setAttribute("transform",`translate(0 ${.5*breathing})`);
    }
  }
  customElements.define("studio-portrait",StudioPortrait);
})();
