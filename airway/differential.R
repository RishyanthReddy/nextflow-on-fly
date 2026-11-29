suppressPackageStartupMessages({
  library(DESeq2)
  library(tximport)
})

args <- commandArgs(trailingOnly = TRUE)
samples <- read.csv(args[[1]], colClasses = "character")
samples$cell_line <- factor(samples$cell_line)
samples$condition <- factor(samples$condition, levels = c("untreated", "treated"))
pair_counts <- table(samples$cell_line, samples$condition)
stopifnot(!anyNA(samples$condition), !anyDuplicated(samples$sample),
          nrow(pair_counts) == 4L, all(pair_counts == 1L))
rownames(samples) <- samples$sample

reference <- gzfile(args[[2]], "rt")
headers <- character()
repeat {
  lines <- readLines(reference, n = 50000L)
  if (!length(lines)) break
  headers <- c(headers, sub("^>", "", lines[startsWith(lines, ">")]))
}
close(reference)
ids <- strsplit(headers, "|", fixed = TRUE)
tx2gene <- data.frame(tx = vapply(ids, "[", "", 1L),
                      gene = vapply(ids, "[", "", 2L))
files <- setNames(file.path(samples$sample, "quant.sf"), samples$sample)
abundance <- tximport(files, type = "salmon", tx2gene = tx2gene, dropInfReps = TRUE)
dds <- DESeqDataSetFromTximport(abundance, samples, design = ~ cell_line + condition)
dds <- dds[rowSums(counts(dds) >= 10) >= 2, ]
dds <- DESeq(dds)
result <- as.data.frame(results(dds, contrast = c("condition", "treated", "untreated")))
result <- cbind(gene_id = rownames(result), result)
result <- result[order(result$padj, result$pvalue), ]
write.table(result, "differential-expression.tsv", sep = "\t", row.names = FALSE, quote = FALSE)
count_table <- cbind(gene_id = rownames(abundance$counts), as.data.frame(abundance$counts))
write.table(count_table, "gene-counts.tsv", sep = "\t", row.names = FALSE, quote = FALSE)

png("pca.png", width = 1200, height = 850, res = 140)
print(plotPCA(varianceStabilizingTransformation(dds, blind = FALSE),
              intgroup = c("condition", "cell_line")))
invisible(dev.off())
writeLines(capture.output(sessionInfo()), "session-info.txt")
