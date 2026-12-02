import type { MadeItem } from "@/lib/make-api";

/** Advisory prompt changes belong with the rendering, apart from the owner's comment. */
export function GenerationComments({ comments }: { comments: MadeItem["generation_comments"] }) {
  if (!comments?.length) return null;
  return (
    <section aria-label="Generation details" className="space-y-1 text-xs">
      <h3 className="font-medium text-fg-muted">Generation details</h3>
      <ul className="space-y-1">
        {comments.map((comment, i) => (
          <li key={i} className="whitespace-pre-wrap break-words text-fg">
            <span className="font-medium text-fg-muted">
              {comment.stage === "translation" ? "Translation" : "Prompt review"}: </span>
            {comment.text}
          </li>
        ))}
      </ul>
    </section>
  );
}
