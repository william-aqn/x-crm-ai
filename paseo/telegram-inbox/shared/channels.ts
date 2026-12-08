// Brand marks from telegram.org/img/t_logo.svg and go.max.ru/brandbook.
type Brand = {name: string; icon: string | {svg: string}; personal?: boolean};
const brands: Record<string, Brand> = {
  telegram: {name: "Telegram", icon: {svg: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
    <circle cx="64" cy="64" r="64" fill="#229ED9"/>
    <path fill="#fff" d="M28.97,63.32 C47.63,55.2 60.07,49.84 66.29,47.25 C84.07,39.86 87.76,38.57 90.17,38.53 C90.7,38.52 91.88,38.65 92.65,39.27 C93.29,39.8 93.47,40.51 93.56,41.01 C93.64,41.5 93.75,42.64 93.67,43.53 C92.7,53.65 88.53,78.2 86.41,89.54 C85.52,94.33 83.75,95.94 82.04,96.1 C78.32,96.44 75.5,93.64 71.9,91.28 C66.27,87.59 63.09,85.29 57.62,81.69 C51.3,77.53 55.4,75.24 59,71.5 C59.94,70.52 76.32,55.62 76.63,54.27 C76.67,54.1 76.71,53.47 76.33,53.14 C75.96,52.81 75.41,52.92 75.01,53.01 C74.44,53.14 65.45,59.09 48.01,70.86 C45.46,72.61 43.15,73.46 41.07,73.42 C38.79,73.37 34.39,72.13 31.12,71.06 C27.12,69.76 23.93,69.07 24.21,66.86 C24.35,65.71 25.94,64.53 28.97,63.32 Z"/>
  </svg>`}},
  // The host can mount this mark more than once, including in hidden sidebar rows.
  // A direct brand fill works in every copy without a document-wide SVG paint reference.
  max: {name: "MAX", icon: {svg: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
    <path fill="#576BFF" fill-rule="evenodd" d="M50.76 0.26C78.29 0.26 99.89 22.6 99.89 50.15C99.89 77.7 77.61 99.49 51.02 99.49C41.59 99.49 37.01 98.16 29.65 92.95C29.14 92.59 28.45 92.68 28.02 93.14C22.36 99.18 7.85 103.43 7.19 95.18C7.19 80.79 0 71.45 0 49.88C0 21.55 23.22 0.26 50.76 0.26ZM51.53 24.81C38.46 24.13 28.26 33.2 26.01 47.38C24.15 59.13 27.45 73.45 30.28 74.18C31.48 74.48 34.36 72.28 36.46 70.3C36.85 69.93 37.45 69.86 37.91 70.15C41.18 72.15 44.88 73.65 48.96 73.86C62.37 74.56 74.26 64.06 74.96 50.65C75.66 37.23 64.94 25.5 51.53 24.8V24.81Z"/>
  </svg>`}},
};

export function channelBrand(code: string): Brand {
  if (code === "telegram_account") return {...brands.telegram, personal: true};
  if (code === "max_account") return {...brands.max, personal: true};
  return Object.prototype.hasOwnProperty.call(brands, code) ? brands[code] : {name: code, icon: "MessageCircle"};
}
