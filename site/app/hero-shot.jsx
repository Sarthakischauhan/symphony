import ScenicStage from './scenic-stage';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

export default function HeroShot() {
  return (
    <ScenicStage className="hero-stage">
      <div className="window float-window">
        <div className="chrome">
          <div className="dots" aria-hidden="true"><i /><i /><i /></div>
          <div className="title">~/acme-api — symphony · v0.0.18</div>
        </div>
        <div className="screen">
          <img
            className="shot-light"
            src={`${basePath}/shots/diff-light.webp`}
            width="2560"
            height="1570"
            alt="Symphony terminal reviewing a diff in src/acme/ratelimit.py"
          />
          <img
            className="shot-dark"
            src={`${basePath}/shots/diff.webp`}
            width="2560"
            height="1570"
            alt="Symphony terminal reviewing a diff in src/acme/ratelimit.py"
          />
        </div>
      </div>
    </ScenicStage>
  );
}
