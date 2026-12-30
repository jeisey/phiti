// The About page: why this exists, how it works, how we treat the data, and a short history. Plain text, nothing
// computed. Every section has a link of its own, such as #/about/approach.
import { st } from './store.js';

// Every line here is meant to stay at ten words or fewer.
const STEPS = [
  ['Someone reports it', 'Neighbors send 311 a photo and ask for a cleanup.'],
  ['We collect it', 'Every morning, we copy new reports from the city.'],
  ['Software reads it', 'Three times a week, software reads names in new photos.'],
  ['Names add up', 'A name counts once it appears in several places.'],
  ['Tags get ranked', 'The score: how often, how widely, how long, how recently.'],
  ['Some get lore', 'If a story was published, we tell it with sources.'],
];
const QUIRKS = [
  ['Most tags go unread', 'Wild lettering beats the software, so every count runs low.'],
  ['Some names are wrong', 'About 2 in 100 were wrong when we checked.'],
  ['We don’t know who', 'We group names on walls, never the people behind them.'],
  ['Closed isn’t always clean', 'The city sometimes closes a report without painting anything.'],
  ['Some photos are junk', 'Tick “Hide junk” to skip most of them.'],
  ['One wall, many photos', 'The same tag can be reported again and again.'],
  ['2026 looks empty', 'The city published almost no photos from March to November.'],
  ['It starts in December 2014', 'The city’s public 311 records begin there.'],
];
const list = (tag, items) => `<${tag}>${items.map(([t, d]) => `<li><b>${t}</b><span>${d}</span></li>`).join('')}</${tag}>`;

const head = (id, text) => `<h2 class="tall" id="${id}">${text} <a class="anchor" href="#/about/${id}" aria-label="Link to this section">#</a></h2>`;

const PAGE = `
<article class="about">
  <header>
    <h1 class="tall">About phiti</h1>
    <p>Photos and records from <a href="https://www.opendataphilly.org/datasets/311-service-and-information-requests/">Philly311</a>.
      Neighborhood boundaries by Abaca Labs, <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>.
      Weather by <a href="https://registry.opendata.aws/noaa-ghcn/">NOAA</a>, neighborhood figures by the <a href="https://www.census.gov/programs-surveys/acs">US Census Bureau</a>.
      Made by Jesse &amp; Daniel. <a href="https://github.com/jeisey/phiti">Source on GitHub</a>.</p>
  </header>

  <section aria-labelledby="why">
    ${head('why', 'Why we made this')}
    <div class="prose">
      <p>phiti started as a mini-hackathon on a Friday night. Philadelphians had sent 311 a decade of graffiti photos, each one asking the city to paint over what was in it. We wanted a way to look through them.</p>
      <p>The name is Philadelphia plus graffiti. Say “fee-TEE”.</p>
    </div>
  </section>

  <section aria-labelledby="how">
    ${head('how', 'How it works')}
    <div class="how">
      <h3>From the wall to this site</h3>
      ${list('ol', STEPS)}
      <h3>Good to know</h3>
      ${list('ul', QUIRKS)}
    </div>
  </section>

  <section aria-labelledby="approach">
    ${head('approach', 'Our approach to public data')}
    <div class="prose">
      <p>Phiti is an independent cultural and civic data project exploring Philadelphia’s graffiti landscape through publicly available Philly311 records.</p>
      <p>We use computer vision, text recognition and statistical analysis to organize photographs, identify recurring inscriptions and explore patterns in the City’s published data. Our goal is to make an otherwise difficult-to-explore public dataset accessible and meaningful, whether for historical research, cultural curiosity or understanding urban conditions.</p>
      <p>Phiti documents names on walls, not the people behind them. An inscription does not establish authorship, identity or unlawful conduct. Counts, rankings and trends describe observations within the available 311 records and should not be interpreted as comprehensive measures of individual activity.</p>
      <p>Our analysis is independent of the City of Philadelphia and does not represent official findings.</p>
    </div>
  </section>

  <section aria-labelledby="history">
    ${head('history', 'History')}
    <div class="prose">
      <h3>Coming to a Wall Near You</h3>
      <p class="dek">Philadelphia graffiti, 1960s–2026</p>
      <p>In Brewerytown, at 30th and Jefferson, there used to be a concrete wall that somebody kept cleaning. Cornbread kept writing his name on it. Decades later, <a href="https://whyy.org/articles/philly-will-rename-a-brewerytown-park-where-graffiti-began-the-new-name-isnt-what-you-think/">telling WHYY about that wall</a>, he sounded pretty pleased with the arrangement. Every cleanup gave him a fresh spot.</p>
      <p>Cornbread gets top billing in most accounts of Philly graffiti’s beginnings. Give him a little company. In the 1960s and early ’70s, Black teenagers including Cool Earl, Sexy Snake and Dr. Cool No. 1 called themselves <em>wall writers</em>. Some gangs marked territory with paint. For a kid trying to get a name across town, the whole thrill was seeing how far beyond your own block it could travel.</p>
      <p>A <a href="https://picturingblackhistory.org/the-graffiti-art-movement-in-philadelphia/">1975 photograph from the 22nd Street trolley station</a> catches the neighborhood itself getting in on the brag. “South Philly – Coming To A Wall Near You!”</p>
      <p>Then there’s the pleasure of getting the letters right. Take the <a href="https://transcription.si.edu/mediaPlayer/sound/44640">Philly wicket</a>, a tall, skinny tag with a lot of flourish. Try following one letter from the bottom up. Now imagine picking out the same writer three neighborhoods over by the way that letter bends. You can recognize somebody’s handwriting in this town without ever learning their name.</p>
      <p>That familiarity cuts both ways. Imagine recognizing the same hand on a storefront you just paid to repaint. Philly’s <a href="https://muralarts.org/about/history/">Anti-Graffiti Network</a>, launched in 1984, grew partly out of neighborhood cleanup efforts in Mantua. It also recruited young writers to paint murals.</p>
      <p>By the 1990s, West Philly writer ESPO was circulating graffiti in print through <a href="https://www.biennial.com/artists/stephen-powers/"><em>On the Go</em></a>. Around 2010, his <a href="https://muralarts.org/artworks/a-love-letter-for-you/"><em>A Love Letter for You</em></a> spread across 50 rooftops along Market Street. The best seat was on the El. He’d kept a writer’s feel for where people look when they’re going somewhere else.</p>
      <p>The underground kept its own hours. One evening in 2023, a <a href="https://streetsdept.com/2023/08/09/a-street-art-outing-with-nine-philly-artists/"><em>Streets Dept</em> photographer</a> expected to meet three artists in South Philly. Nine showed up. They walked together, putting up stickers, wheatpastes and the occasional tag.</p>
      <p>In 2026, <a href="https://muralarts.org/artworks/construction-of-style-2/"><em>Construction of Style</em></a> gave graffiti artists 250 feet of wall at Second and Callowhill to answer one another in paint. That exchange is easy to miss on an ordinary block. You see a name. Somebody else sees who’s been by since yesterday.</p>
    </div>
  </section>
</article>`;

export function mount(root) {
  root.innerHTML = PAGE;
  for (const a of root.querySelectorAll('a:not(.anchor)')) Object.assign(a, { target: '_blank', rel: 'noopener' });
  let part = '';
  return {
    update() {
      if (part === st.part) return;
      part = st.part;
      // After a frame: the header is shorter on this page, and that decides where a section starts.
      requestAnimationFrame(() => setTimeout(() => {
        const at = /^[a-z]+$/.test(part) && root.querySelector(`#${part}`);
        at ? at.closest('section').scrollIntoView() : scrollTo(0, 0);
      }));
    },
  };
}
