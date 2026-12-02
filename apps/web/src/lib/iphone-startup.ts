const portraitSizes = [
  [375, 667, 2],
  [375, 812, 3],
  [390, 844, 3],
  [393, 852, 3],
  [402, 874, 3],
  [414, 736, 3],
  [414, 896, 2],
  [414, 896, 3],
  [420, 912, 3],
  [428, 926, 3],
  [430, 932, 3],
  [440, 956, 3],
] as const;

export const iphoneStartupImages = portraitSizes.map(([width, height, scale]) => {
  const pixelWidth = width * scale;
  const pixelHeight = height * scale;
  const size = `${pixelWidth}x${pixelHeight}`;
  return {
    size,
    pixelWidth,
    pixelHeight,
    scale,
    url: `/pwa-startup/${size}`,
    media: `(device-width: ${width}px) and (device-height: ${height}px) and (-webkit-device-pixel-ratio: ${scale}) and (orientation: portrait)`,
  };
});
