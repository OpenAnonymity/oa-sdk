import { readFileSync } from 'node:fs';
import provider from './services/privacyPass.js';

// The public wrapper logs on initialization. Keep stdout reserved for JSON.
console.log = console.error;

try {
    if (!globalThis.crypto?.subtle) process.exit(2);
    const input = JSON.parse(readFileSync(0, 'utf8'));
    const results = [];
    if (input.operation === 'blind') {
        for (let i = 0; i < input.count; i++) {
            const { blindedRequest, serializedState } = await provider.createSingleTokenRequest(input.publicKey);
            results.push([blindedRequest, serializedState]);
        }
    } else if (input.operation === 'finalize') {
        for (const [response, state] of input.pairs) {
            results.push(await provider.finalizeToken(response, state));
        }
    } else {
        throw new Error('Unknown ticket operation');
    }
    process.stdout.write(JSON.stringify(results));
} catch {
    // Inputs and blinding state must stay out of diagnostics.
    process.exitCode = 1;
}
