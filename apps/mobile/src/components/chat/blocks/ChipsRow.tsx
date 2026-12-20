import { Pressable, Text, View } from 'react-native';
import type { Chip } from '../../../chat/types';
import { chipA11yLabel } from '../../../chat/blocks';
import type { ChipState } from '../../../chat/blocks';
import type { BlockStyles } from './blockStyles';

/** Up to four rounded chips that wrap; each is a 44 pt button. A tap sends the chip id, never text. */
export function ChipsRow({ chips, state, styles: s, onPress }: {
  chips: Chip[]; state: ChipState; styles: BlockStyles; onPress: (chipId: string) => void;
}) {
  if (chips.length === 0) return null;
  const off = state !== 'enabled';
  return (
    <View style={s.chipsRow}>
      {chips.map((c) => (
        <Pressable
          key={c.id}
          disabled={off}
          onPress={() => onPress(c.id)}
          style={({ pressed }) => [s.chip, off && s.chipOff, pressed && !off && { opacity: 0.75 }]}
          accessibilityRole="button"
          accessibilityLabel={chipA11yLabel(c, state)}
          accessibilityState={{ disabled: off }}
        >
          <Text style={s.chipText}>{c.label}</Text>
        </Pressable>
      ))}
    </View>
  );
}
