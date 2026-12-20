import { Text } from 'react-native';
import type { Block } from '../../../chat/types';
import { blockRenderMode } from '../../../chat/blocks';
import { BlockFrame } from './common';
import type { BlockCtx } from './common';
import { ScoreStrip } from './ScoreStrip';
import { DriverList } from './DriverList';
import { PriceCard } from './PriceCard';
import { RankedList } from './RankedList';
import { CompareGrid } from './CompareGrid';
import { HoldingsList } from './HoldingsList';
import { TradeCard } from './TradeCard';
import { NewsList } from './NewsList';
import { FactList } from './FactList';

interface Props { block: Block; ctx: BlockCtx; focus?: boolean; collapsible?: boolean }

/** One block: the visual for a known, well-formed type; "Not available" when missing; else its plain text. */
export function BlockView({ block, ctx, focus, collapsible }: Props) {
  const mode = blockRenderMode(block);
  if (mode === 'missing') {
    return (
      <BlockFrame block={block} ctx={ctx} focus={focus}>
        <Text style={ctx.styles.notAvailable}>Not available</Text>
      </BlockFrame>
    );
  }
  if (mode === 'text') {
    const lines = block.text.split('\n').map((l) => l.trim()).filter(Boolean);
    return (
      <BlockFrame block={block} ctx={ctx} focus={focus}>
        {lines.length ? lines.map((l, i) => <Text key={i} style={ctx.styles.textLine}>{l}</Text>)
          : <Text style={ctx.styles.notAvailable}>Not available</Text>}
      </BlockFrame>
    );
  }
  switch (block.type) {
    case 'score_strip': return <ScoreStrip block={block} ctx={ctx} focus={focus} />;
    case 'driver_list': return <DriverList block={block} ctx={ctx} focus={focus} />;
    case 'price_card': return <PriceCard block={block} ctx={ctx} focus={focus} />;
    case 'ranked_list': return <RankedList block={block} ctx={ctx} focus={focus} />;
    case 'compare_grid': return <CompareGrid block={block} ctx={ctx} focus={focus} />;
    case 'holdings_list': return <HoldingsList block={block} ctx={ctx} focus={focus} />;
    case 'trade_card': return <TradeCard block={block} ctx={ctx} focus={focus} collapsible={collapsible} />;
    case 'news_list': return <NewsList block={block} ctx={ctx} focus={focus} />;
    case 'fact_list': return <FactList block={block} ctx={ctx} focus={focus} />;
    default: return null;
  }
}
