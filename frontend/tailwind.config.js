/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}"
  ],
  theme: {
    extend: {
      colors: {
        ink: "#11100e",
        sand: "#ede7dc",
        clay: "#c46f4c",
        sage: "#49665b"
      },
      boxShadow: {
        float: "0 24px 60px rgba(20, 16, 12, 0.14)",
        insetGlow: "inset 0 1px 0 rgba(255, 255, 255, 0.7)"
      },
      animation: {
        "slow-spin": "spin 10s linear infinite"
      }
    }
  },
  plugins: []
};
