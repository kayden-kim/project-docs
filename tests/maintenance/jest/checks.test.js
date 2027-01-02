test('passes', () => expect(1 + 1).toBe(2));
test('assertion', () => expect(1 + 1).toBe(3));
test('assertion with a message', () => expect(1 + 1).toBe(3));
test('missing exception', () => expect(() => 1).toThrow(TypeError));
test('type error', () => null.total);
test('plain error', () => { throw new Error('negative balance'); });
test('timeout', () => new Promise(() => {}), 20);
describe('broken beforeAll', () => {
  beforeAll(() => { throw new Error('no database'); });
  test('never runs', () => {});
});
describe('broken beforeEach', () => {
  beforeEach(() => { throw new TypeError('no database'); });
  test('never starts', () => {});
});
describe('broken afterEach', () => {
  afterEach(() => { throw new TypeError('lock is still held'); });
  test('passes before teardown', () => {});
  test('assertion before teardown', () => expect(1 + 1).toBe(3));
});
