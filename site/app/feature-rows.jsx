import ScenicStage from './scenic-stage';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

const rows = [
  {
    id: 'web',
    title: 'The same session in your browser.',
    body: 'Symphony Web opens the terminal session with a file tree, composer, and change review.',
    shot: 'web-cockpit',
    width: 2560,
    height: 1570,
    chrome: 'symphony web · 127.0.0.1',
    alt: 'Symphony Web workspace with the session list, composer, and file tree',
  },
  {
    id: 'diff',
    title: 'Review every change side by side.',
    body: 'Open the split diff to compare the old and new file before you approve.',
    shot: 'web-diff-context',
    width: 2560,
    height: 1570,
    chrome: 'symphony web · src/acme/ratelimit.py',
    alt: 'Symphony Web split diff comparing two versions of src/acme/ratelimit.py',
    flip: true,
  },
  {
    id: 'effort',
    title: 'Pick the model and how hard it thinks.',
    body: 'Switch models and set reasoning effort from low to max without leaving the session.',
    shot: 'effort',
    width: 3200,
    height: 1962,
    chrome: 'symphony · effort',
    alt: 'Symphony terminal reasoning effort slider set to high',
  },
  {
    id: 'threads',
    title: 'Pick up any earlier thread.',
    body: 'Search past sessions and link one back into the prompt.',
    shot: 'threads-skills',
    width: 3200,
    height: 1962,
    chrome: 'symphony · threads',
    alt: 'Symphony terminal thread picker listing recent sessions',
    flip: true,
  },
];

export default function FeatureRows() {
  return (
    <div className="feature-rows">
      {rows.map((row) => (
        <article className={`feature-row${row.flip ? ' flip' : ''}`} key={row.id} aria-labelledby={`feature-${row.id}`}>
          <div className="feature-copy">
            <h2 id={`feature-${row.id}`}>{row.title}</h2>
            <p>{row.body}</p>
          </div>
          <ScenicStage className="feature-stage">
            <div className="window float-window">
              <div className="chrome">
                <div className="dots" aria-hidden="true"><i /><i /><i /></div>
                <div className="title">{row.chrome}</div>
              </div>
              <div className="screen">
                <img className="shot-light" src={`${basePath}/shots/${row.shot}-light.webp`} width={row.width} height={row.height} alt={row.alt} loading="lazy" />
                <img className="shot-dark" src={`${basePath}/shots/${row.shot}.webp`} width={row.width} height={row.height} alt={row.alt} loading="lazy" />
              </div>
            </div>
          </ScenicStage>
        </article>
      ))}
    </div>
  );
}
