import { useState } from "react";

export const DropperPhotos = ({ urls = [], name, testId }) => {
  const [failed, setFailed] = useState({});
  const photos = [...new Set(urls)].filter(u => typeof u === "string" && u.startsWith("https://"));
  if (!photos.length) return null;
  return <div className="mt-3 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2" data-testid={testId}>
    {photos.map((url, index) => <a href={url} key={url} target="_blank" rel="noopener noreferrer" className="block aspect-square min-w-0 border border-border bg-white hover:border-[#EE7B22] transition-colors" data-testid={`${testId}-open-${index}`} aria-label={`Ampliar foto ${index + 1} de ${name}`}>
      {failed[url] ? <span className="text-xs p-3 block text-amber-800" data-testid={`${testId}-error-${index}`}>Foto indisponível</span> : <img src={url} alt={`${name} — foto ${index + 1}`} className="w-full h-full object-contain p-1" loading="lazy" data-testid={`${testId}-image-${index}`} onError={() => setFailed(previous => ({ ...previous, [url]: true }))} />}
    </a>)}
  </div>;
};