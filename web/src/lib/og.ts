/** Where a docs page's social card is served: /og/overview.jpg, /og/quickstart.jpg, /og/theming/colours.jpg. */
export const ogPathForDoc = (id: string) => `/og/${id === "index" ? "overview" : id}.jpg`;
