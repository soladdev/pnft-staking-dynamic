# pNFT Staking Program

An Anchor-based Solana program for staking programmable NFTs (pNFTs) and distributing configurable token rewards. The project includes the on-chain staking program, TypeScript helpers, and a command-line interface for administrator and user operations.

## Features

- Stake and unstake programmable NFTs.
- Track per-user staking state through program-derived accounts.
- Configure reward settings from an administrator wallet.
- Enable, disable, and update daily reward distribution.
- Query global pool state and user staking status from the CLI.

## Project Structure

```text
programs/staking/       Anchor program source code
cli/                    Command-line interface commands
lib/                    TypeScript transaction builders, constants, and helpers
tests/                  Anchor test suite
target/idl/staking.json Generated Anchor IDL
```

## Prerequisites

Install the following before building or running the project:

- Node.js and Yarn
- Rust and Solana CLI
- Anchor CLI
- A funded Solana wallet keypair, for example `key.json`

## Installation

Clone the repository and install dependencies:

```bash
yarn
```

The CLI uses `ANCHOR_WALLET=./key.json` by default through the `yarn script` command. Place your wallet keypair at `./key.json`, or pass a custom keypair path with `-k`.

## Configuration

The default program configuration is defined in:

- `Anchor.toml` for the Anchor provider, cluster, and deployed program address.
- `programs/staking/src/lib.rs` for the on-chain `declare_id!`.
- `lib/constant.ts` for TypeScript-side program constants.
- `cli/command.ts` for CLI defaults such as cluster, RPC endpoint, and keypair path.

Most CLI commands support these shared options:

```bash
yarn script <command> --env <cluster> --rpc <rpc-url> --keypair <wallet-path>
```

Example:

```bash
yarn script status --env devnet --keypair ./key.json
```

## Build and Deploy

Build the Anchor program:

```bash
anchor build
```

Get the generated program ID:

```bash
solana-keygen pubkey ./target/deploy/staking-keypair.json
```

Update the program ID in both locations:

```rust
declare_id!("<PROGRAM_ID>");
```

```toml
[programs.devnet]
staking = "<PROGRAM_ID>"
```

Rebuild and deploy the program:

```bash
anchor build
solana program deploy ./target/deploy/staking.so
```

After deployment, initialize the global staking pool:

```bash
yarn script init
```

If rewards are enabled, ensure the reward vault is funded with the configured reward token mint.

## CLI Usage

### Administrator Commands

Initialize the global staking pool:

```bash
yarn script init
```

View global pool information and reward vault state:

```bash
yarn script status
```

Transfer administrator authority:

```bash
yarn script change-admin --new_admin <NEW_ADMIN_ADDRESS>
```

Enable or disable rewards:

```bash
yarn script change-reward-enable --new_reward_enable <0_OR_1>
```

Set the reward token mint:

```bash
yarn script change-reward-mint --new_mint <REWARD_MINT_ADDRESS>
```

Update the daily reward rate:

```bash
yarn script change-reward-per-day --new_reward_per_day <REWARD_AMOUNT_PER_DAY>
```

### User Commands

Initialize the caller's user pool account:

```bash
yarn script init-user
```

Stake a pNFT:

```bash
yarn script lock --mint <NFT_MINT_ADDRESS>
```

Unstake a pNFT:

```bash
yarn script unlock --mint <NFT_MINT_ADDRESS>
```

Claim accumulated rewards:

```bash
yarn script claim-reward
```

View a user's staking status:

```bash
yarn script user-status --user_address <USER_ADDRESS>
```

## Development

Run the Anchor test suite:

```bash
anchor test
```

Run Prettier checks:

```bash
yarn lint
```

Format TypeScript and JavaScript files:

```bash
yarn lint:fix
```

## Notes

- Keep `declare_id!` and `Anchor.toml` synchronized with the deployed program ID.
- Review all wallet and RPC configuration before submitting transactions.
- Do not commit private keypair files such as `key.json`.
