import { Plus, Trash2 } from 'lucide-react';
import type { ReactNode } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';

interface StringListEditorProps {
  label: string;
  icon: ReactNode;
  values: string[];
  onChange: (values: string[]) => void;
  placeholder: string;
  addLabel: string;
}

/** One-input-per-entry editor for a flat list of strings (key features,
 *  technical requirements). All updates are immutable copies. */
const StringListEditor = ({
  label,
  icon,
  values,
  onChange,
  placeholder,
  addLabel,
}: StringListEditorProps) => {
  const replaceAt = (index: number, next: string) =>
    onChange(values.map((value, i) => (i === index ? next : value)));

  const removeAt = (index: number) => onChange(values.filter((_, i) => i !== index));

  return (
    <div>
      <h4 className="text-sm font-medium text-[#a3a3a3] mb-2 flex items-center gap-2">
        {icon}
        {label}
      </h4>
      <div className="space-y-2">
        {values.map((value, idx) => (
          <div key={idx} className="flex items-center gap-2">
            <Input
              value={value}
              onChange={(e) => replaceAt(idx, e.target.value)}
              placeholder={placeholder}
              className="bg-[rgba(255,255,255,0.025)] border-[rgba(255,255,255,0.07)] text-[#F4F6FF] rounded-xl"
            />
            <Button
              variant="ghost"
              size="sm"
              aria-label={`Remove ${label} ${idx + 1}`}
              onClick={() => removeAt(idx)}
              className="text-[#737373] hover:text-[#F87171] shrink-0"
            >
              <Trash2 className="w-4 h-4" />
            </Button>
          </div>
        ))}
      </div>
      <Button
        variant="ghost"
        size="sm"
        onClick={() => onChange([...values, ''])}
        className="text-[#E0B954] mt-2"
      >
        <Plus className="w-4 h-4 mr-1" />
        {addLabel}
      </Button>
    </div>
  );
};

export default StringListEditor;
