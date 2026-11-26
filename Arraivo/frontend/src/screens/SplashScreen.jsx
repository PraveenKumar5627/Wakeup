import React, { useEffect } from 'react';
import StatusBar from '../components/StatusBar';
import arraivoSplash from '../assets/arraivo_splash.png';

export default function SplashScreen({ onFinish }) {
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const forceSplash = params.get('splash') === '1' || params.get('splash') === 'true';

    const timer = setTimeout(() => {
      if (forceSplash) return;
      onFinish();
    }, 2500);

    return () => clearTimeout(timer);
  }, [onFinish]);

  return (
    <div className="screen-splash" onClick={onFinish}>
      <StatusBar theme="dark" />
      <div className="splash-pure-content">
        <img
          src={arraivoSplash}
          alt="Arraivo"
          className="splash-pure-img"
        />
      </div>
    </div>
  );
}

