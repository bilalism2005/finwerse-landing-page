import { test } from 'node:test';
import assert from 'node:assert/strict';
import { canConfirmDelete, deleteErrorMessage } from './deleteAccount.ts';

test('the button enables only for exactly DELETE', () => {
  for (const t of ['delete', 'DELET', 'DELETE ', ' DELETE', '', 'Delete']) assert.equal(canConfirmDelete(t), false, t);
  assert.equal(canConfirmDelete('DELETE'), true);
});

test("the server's plain sentence is shown as it is", () => {
  const msg = 'Ask AI is still answering. Wait for it to finish, then try again.';
  assert.equal(deleteErrorMessage({ response: { status: 409, data: { detail: msg } } }), msg);
  assert.equal(deleteErrorMessage({ response: { status: 502, data: JSON.stringify({ detail: 'Your data is deleted.' }) } }), 'Your data is deleted.');
  assert.equal(deleteErrorMessage({ response: { status: 409, data: { code: 'thread_busy', message: msg } } }), msg);
  assert.equal(deleteErrorMessage({ response: { status: 500, data: { detail: { code: 'x', message: 'Nothing was changed.' } } } }), 'Nothing was changed.');
});

test('no raw body: object details and unknown errors get a fixed sentence', () => {
  assert.equal(
    deleteErrorMessage({ response: { status: 422, data: { detail: [{ loc: ['body'], msg: 'x' }] } } }),
    'We could not check your request. Please try again.',
  );
  assert.equal(
    deleteErrorMessage({ response: { status: 500, data: '<html>boom</html>' } }),
    'We could not delete your account. Nothing was changed. Please try again.',
  );
  assert.match(deleteErrorMessage({ response: { status: 404, data: { detail: 'Not Found' } } }), /not ready/);
  assert.match(deleteErrorMessage(new Error('Network Error')), /connection/);
  assert.match(deleteErrorMessage({ response: { status: 503 } }), /Nothing was changed/);
});
