-- A stored colour that is not a plain CSS colour becomes empty. The pattern is the one in backend/colors.py.
-- Reads already returned such a value as empty; this removes it from storage.
UPDATE workspaces SET color = ''
WHERE color <> ''
  AND color !~ '^(#([0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})|[A-Za-z]{1,24}|(rgb|rgba|hsl|hsla)\([0-9.,%/ ]{1,48}\))$';

UPDATE instances SET color = ''
WHERE color IS NOT NULL AND color <> ''
  AND color !~ '^(#([0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})|[A-Za-z]{1,24}|(rgb|rgba|hsl|hsla)\([0-9.,%/ ]{1,48}\))$';
