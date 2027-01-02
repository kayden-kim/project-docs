export default {
  fullyParallel: true, retries: 1, timeout: 300, workers: 1,
  reporter: [['blob'], ['json', { outputFile: process.env.PLAYWRIGHT_JSON_OUTPUT_FILE }]],
};
